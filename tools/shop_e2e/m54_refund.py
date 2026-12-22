"""Replay one completed synthetic refund message. No real payments, DB writes or new decisions."""

import argparse
import json
from pathlib import Path
import subprocess
import time
from tools.shop_demo import runtime
from tools.shop_demo.state import ROOT, load, locked
from . import evidence
from .m54_load import target

# Run inside the owned disposable broker. Its local connection never leaves the container.
BROKER = r"""
import os,urllib.request,base64,json,sys
def api(endpoint,data=None):
    env=os.environ
    auth=(env["RABBITMQ_DEFAULT_USER"]+":"+env["RABBITMQ_DEFAULT_PASS"]).encode()
    req=urllib.request.Request("http://127.0.0.1:15672/api/"+endpoint,headers={
        "Authorization":"Basic "+base64.b64encode(auth).decode(),"Content-Type":"application/json"},
        data=json.dumps(data).encode() if data else None)
    return json.load(urllib.request.urlopen(req,timeout=4))
queue="shop_agent_stack.refunds.v1"
if len(sys.argv)==2:
    result=api("exchanges/%2Fshop_agent_stack/amq.default/publish",
        dict(properties={"content_type":"text/plain","message_id":"refund:"+sys.argv[1],"delivery_mode":2},
             routing_key=queue,payload=sys.argv[1],payload_encoding="string"))
    print(json.dumps({"routed":result["routed"]}))
else:
    q=api("queues/%2Fshop_agent_stack/"+queue)
    parked=api("queues/%2Fshop_agent_stack/"+queue+".parking")
    print(json.dumps(dict(ack=q.get("message_stats",{}).get("ack",0),
        pending=q["messages_unacknowledged"],ready=q["messages_ready"],parked=parked["messages"])))
"""


def confirmed(before, after):
    return after["ack"] == before["ack"] + 1 and all(
        row[key] == 0 for row in (before, after) for key in ("ready", "pending", "parked")
    )


def disposable(name, options):
    if name == "m63-demo":
        return (
            options.get("retrieval") == "hybrid"
            and options.get("model_network") is False
            and all(options.get(k) is True for k in (
                "fixture", "seed_import", "local_planner", "local_shopping",
                "product_recall", "deterministic_selection", "a2a",
            ))
        )
    if name == "m512-demo":
        return options.get("model_network") is False and all(
            options.get(k) is True
            for k in ("fixture", "local_planner", "local_shopping", "product_recall")
        )
    if name.startswith("m58-"):
        return options.get("local_shopping") is True and options.get("local_planner") is True
    return name.startswith("m54-") or (
        name.startswith(("m56-", "m57-")) and options.get("local_planner") is True
    )


def replay(state):
    with locked(ROOT, state):
        owner, spec = load(ROOT, state)
        if not disposable(state.name, owner["options"]):
            raise ValueError("expected isolated M5.4, M5.6–M5.8 or m512-demo fixture or M6.9 hybrid rehearsal")
        target(owner["options"])
        project = owner["project"]
        runtime.local_engine(state)
        current = runtime.resources(state, project)
        runtime.require_volumes(runtime._life(state), current)
        if not runtime._status(state, owner, spec, current)["ready"]:
            raise ValueError("demo unavailable")
        data = evidence.receipt(state / "receipts/refunded.json", True)

        def execute(service, *args, stdin=None):
            raw = subprocess.check_output(
                [*runtime.DOCKER, "exec", "-i", f"{project}-{service}-1", *args],
                input=stdin,
                text=True,
                timeout=20,
                env=runtime.environment(),
            )
            return json.loads(raw)

        def readback():
            sql = 'MYSQL_PWD="$MYSQL_PASSWORD" mysql --batch --skip-column-names --raw -ushop_agent_stack -Dshop_agent_stack'
            return evidence.verify_readback(
                data, execute("mysql", "sh", "-c", sql, stdin=evidence.readback_sql(data)), True
            )

        def broker(*args):
            return execute("rabbitmq", "python3", "-c", BROKER, *args)

        readback()
        before = broker()
        if before["ack"] < 1 or any(before[k] for k in ("pending", "ready", "parked")):
            raise ValueError("need a completed synthetic delivery and idle queue")
        started = time.monotonic()
        if broker(str(data["case_id"]))["routed"] is not True:
            raise ValueError("unrouted")
        for _ in range(30):
            time.sleep(1)
            if confirmed(before, broker()):
                row = readback()
                return dict(
                    ack_delta=1,
                    seconds=time.monotonic() - started,
                    ledger_count=row["ledger_count"],
                    ledger_amount=row["ledger_amount"],
                    done_jobs=row["done_jobs"],
                    refund_events=row["refund_events"],
                )
        raise TimeoutError("delivery unverified")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    print(json.dumps(replay(parser.parse_args().state.resolve())))
