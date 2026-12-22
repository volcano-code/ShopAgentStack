"""Exercise the deployed Agent code and Java/MCP on an idle synthetic fixture."""

from argparse import ArgumentParser
from pathlib import Path
from contextlib import contextmanager
import json
import subprocess
from uuid import uuid4

import httpx
from experiments.m63.study import audit, decode, encode, spec, require
from tools.shop_demo import runtime
from tools.shop_demo.state import ROOT, load, locked
from .m62r_sku import require_fixture, mysql_id

STATE = ROOT / ".local/m63-demo"


def business_counts(container):
    sql = "SELECT (SELECT COUNT(*) FROM shop_agent_stack_operation),(SELECT COUNT(*) FROM shop_agent_stack_after_sale);"
    text = runtime.command(
        STATE,
        "m63-count",
        [
            *runtime.DOCKER,
            "exec",
            "-i",
            container,
            "sh",
            "-c",
            'MYSQL_PWD="$MYSQL_PASSWORD" mysql -ushop_agent_stack -Dshop_agent_stack --batch --skip-column-names',
        ],
        input_text=sql,
        timeout=30,
    )
    return list(map(int, text.strip().split()))


@contextmanager
def inventory(port):
    """Keep administrator authority in the host. Only a single seed SKU can change."""
    with httpx.Client(
        base_url=f"http://127.0.0.1:{port}/api/admin", trust_env=False, timeout=15
    ) as client:
        (account,) = [
            a
            for a in json.loads((STATE / "accounts.json").read_text())
            if a["role"] == "ADMIN"
        ]

        def api(path, payload=None):
            result = (
                client.get(path) if payload is None else client.post(path, json=payload)
            ).json()
            require(result["code"] == 200, "fixture request failed")
            return result.get("data")

        info = api("/admin/login", {k: account[k] for k in ("username", "password")})
        client.headers["Authorization"] = info["tokenHead"] + info["token"]
        path = "/shop_agent_stack/catalog/10066"

        def read():
            p = api(path)
            (item,) = p["skus"]
            require(
                item["id"] == 10066
                and item["lock_stock"] == 0
                and p["publish_status"] == 1,
                "wrong fixture",
            )
            return item["stock"]

        def change(previous, now):
            api(
                path + "/changes",
                dict(
                    requestId=str(uuid4()),
                    action="STOCK",
                    expected=previous,
                    value=now - previous,
                    skuId=10066,
                    reason="M63 isolated development scenario",
                ),
            )
            require(read() == now, "stock update not observed")

        initial = read()
        require(initial == 140, "seed quantity")
        pending = None

        def adjust(action):
            nonlocal pending
            if action == "restore":
                require(pending is not None, "duplicate restoration")
                change(pending, initial)
                pending = None
            else:
                require(
                    action in ("stock", "stale")
                    and pending is None
                    and read() == initial,
                    "fault sequence",
                )
                pending = 0 if action == "stock" else initial - 1
                change(initial, pending)

        try:
            yield adjust
        finally:
            if pending is not None and read() == pending:
                change(pending, initial)
            require(read() == initial, "stock restoration failed")


def collect(folder):
    folder.mkdir(mode=0o700)
    with locked(ROOT, STATE):
        owner, layout = load(ROOT, STATE)
        opt = owner["options"]
        require_fixture(opt)
        require(
            opt.get("deterministic_selection") is True, "deterministic fixture required"
        )
        project = owner["project"]
        runtime.local_engine(STATE)
        current = runtime.resources(STATE, project)
        runtime.require_volumes(runtime._life(STATE), current)
        require(
            runtime._status(STATE, owner, layout, current)["ready"], "demo not ready"
        )
        database = mysql_id(current, project, opt)
        before = business_counts(database)
        # Join the owned network without asking Compose to reconcile or
        # recreate any services. No mounts of the running Agent's /data.
        (agent,) = [
            c
            for c in current["container"]
            if c["Config"]["Labels"]["com.docker.compose.service"] == "agent"
        ]
        network = project + "_business"
        require(
            network in agent["NetworkSettings"]["Networks"],
            "isolated network is not ready",
        )
        source = ROOT / "experiments"
        require(not source.is_symlink(), "use the local experiment source")
        cmd = [
            *runtime.DOCKER,
            "run",
            "--pull",
            "never",
            "--name",
            project + "-trial",
            "--network",
            network,
            "--rm",
            "-i",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--tmpfs",
            "/tmp:rw,nosuid,size=96m",
            "-v",
            f"{source}:/app/experiments:ro",
            "-v",
            f"{ROOT}/catalog/products.tsv:/app/catalog/products.tsv:ro",
            "-e",
            "SHOP_AGENT_STACK_M63_FIXTURE=isolated",
            "-e",
            "SHOP_AGENT_STACK_ENABLE_TEST_PROVIDER=true",
            "-e",
            "SHOP_AGENT_STACK_PRODUCT_RECALL=true",
            "-e",
            "SHOP_AGENT_STACK_LOCAL_PLANNER=true",
            "-e",
            "SHOP_AGENT_STACK_LOCAL_SHOPPING=true",
            "-e",
            "SHOP_AGENT_STACK_PRODUCT_SELECTOR=deterministic",
            agent["Image"],
            "python",
            "-B",
            "-m",
            "experiments.m63.live",
        ]
        lock = spec()
        with (
            inventory(opt["port"]) as adjust,
            (folder / "runs.jsonl").open("x") as f,
            subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                text=True,
                env=runtime.environment(),
            ) as proc,
        ):
            try:
                header = decode(proc.stdout.readline())
                require(
                    header["kind"] == "protocol"
                    and encode(header["value"]) == encode(lock),
                    "deployed code mismatch",
                )
                (folder / "protocol.json").write_text(encode(lock) + "\n")
                print("ok", file=proc.stdin, flush=True)
                for line in proc.stdout:
                    msg = decode(line)
                    if msg["kind"] == "fixture":
                        adjust(msg["value"])
                        print("ok", file=proc.stdin, flush=True)
                    else:
                        require(msg["kind"] == "case", "unexpected trial result")
                        row = msg["value"]
                        print(encode(row), file=f, flush=True)
                        print(row["case"], row["arm"], len(row["turns"]), flush=True)
                require(proc.wait(timeout=30) == 0, "trial failed")
            finally:
                if proc.poll() is None:
                    proc.terminate()
        after = business_counts(database)
        require(before == after and len(before) == 2, "unexpected after-sale operation")
        (folder / "business.json").write_text(
            encode(dict(before=before, after=after, restored=True)) + "\n"
        )
        report = audit(folder)
        (folder / "summary.json").write_text(encode(report) + "\n")
        print(encode(report))


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    collect(p.parse_args().folder)
