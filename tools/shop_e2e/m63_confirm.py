"""One simulated paid order on the dedicated M6.3 fixture. No live payment."""

import json
from time import sleep
from uuid import UUID, uuid4

import httpx

from experiments.m63.study import require
from tools.shop_demo import runtime
from tools.shop_demo.state import ROOT, load, locked
from .m62r_sku import mysql_id, require_fixture
from .m63_study import STATE


def expire(container, preview, order, customer):
    # Precisely one unconsumed operation from this isolated test. Never inspect
    # or modify the confirmation value or the underlying order.
    operation = str(UUID(preview["id"]))
    require(type(order) is int and order > 0 and customer.isalnum(), "test identifiers")
    query = f"""UPDATE shop_agent_stack_operation o JOIN ums_member m ON m.id=o.member_id
        SET o.expires_at=TIMESTAMPADD(SECOND,-1,NOW())
        WHERE o.id='{operation}' AND o.order_id={order} AND m.username='{customer}'
        AND o.status='PREVIEW' AND o.consumed_at IS NULL;
        SELECT ROW_COUNT();"""
    count = runtime.command(
        STATE,
        "m63-expiry",
        [
            *runtime.DOCKER,
            "exec",
            "-i",
            container,
            "sh",
            "-c",
            'MYSQL_PWD="$MYSQL_PASSWORD" mysql -ushop_agent_stack -Dshop_agent_stack --batch --skip-column-names',
        ],
        input_text=query,
        timeout=20,
    )
    require(count.strip() == "1", "test preview missing")


def fixture_customer(client):
    def api(path, payload=None, token="", *, side="portal", form=False):
        response = client.request(
            "GET" if payload is None else "POST",
            f"/api/{side}" + path,
            headers={"Authorization": token},
            **(
                {"data": payload}
                if form
                else {"json": payload}
                if payload is not None
                else {}
            ),
        )
        require(response.status_code == 200, "unexpected HTTP response on " + side)
        data = response.json()
        if side == "agent":
            return data
        require(data["code"] == 200, "fixture service rejected " + side + " operation")
        return data.get("data")

    user = "m63" + uuid4().hex[:14]
    phone = "000" + str(uuid4().int % 100000000).zfill(8)
    credentials = dict(username=user, password=uuid4().hex + "Aa9!")
    code = api("/sso/getAuthCode?telephone=" + phone)
    api("/sso/register", dict(credentials, telephone=phone, authCode=code), form=True)
    auth = api("/sso/login", credentials, form=True)
    token = auth["tokenHead"] + auth["token"]

    def portal(path, payload=None):
        return api(path, payload, token)

    def agent(path, payload=None):
        return api(path, payload, token, side="agent")

    return api, user, portal, agent


def run(client, container):
    api, user, portal, agent = fixture_customer(client)
    (account,) = [
        a
        for a in json.loads((STATE / "accounts.json").read_text())
        if a["role"] == "ADMIN"
    ]
    admin = api(
        "/admin/login", {k: account[k] for k in ("username", "password")}, side="admin"
    )

    def policy(path, payload=None):
        return api(
            "/shop_agent_stack/policies" + path,
            {} if payload is None else payload,
            admin["tokenHead"] + admin["token"],
            side="admin",
        )

    portal(
        "/member/address/add",
        dict(
            name="Synthetic",
            phoneNumber="00000000000",
            defaultStatus=0,
            province="Test",
            city="Test",
            region="Test",
            detailAddress="Isolated M63",
        ),
    )
    address = portal("/member/address/list")[0]["id"]
    portal(
        "/cart/add",
        dict(productId=1, productSkuId=1, quantity=1, productCategoryId=1, price=49.90),
    )
    (cart,) = portal("/cart/list")
    order = portal(
        "/order/generateOrder",
        dict(memberReceiveAddressId=address, payType=0, cartIds=[cart["id"]]),
    )["order"]
    require(float(order["payAmount"]) == 49.9, "fixture price")
    oid = order["id"]
    portal(f"/shop_agent_stack/orders/{oid}/simulate-payment", {})

    def receipts():
        return [
            r for r in portal("/shop_agent_stack/after-sales") if r["order_id"] == oid
        ]

    sid = agent("/sessions", {})["id"]

    def ask(message):
        r = agent(
            f"/sessions/{sid}/runs",
            dict(provider="fixture", request_id=str(uuid4()), message=message),
        )
        for _ in range(100):
            r = agent("/runs/" + r["id"])
            if r["status"] not in ("QUEUED", "RUNNING"):
                return r
            sleep(0.15)
        raise ValueError("no terminal result")

    def preview():
        r = ask(f"申请售后，订单 {oid}，原因：隔离演示包装损坏")
        require(
            r["status"] == "WAITING_CONFIRMATION" and not receipts(), "preview boundary"
        )
        (p,) = [e["data"] for e in r["events"] if e["kind"] == "preview"]
        require(
            type(p.get("policy_epoch")) is int and p["policy_changed"] is False,
            "unbound preview",
        )
        return r["id"], p

    def confirm(pair):
        rid, p = pair
        return agent(
            f"/runs/{rid}/confirm",
            dict(operation_id=p["id"], confirmation_token=p["confirmationToken"]),
        )

    def blocked(pair):
        r = confirm(pair)
        require(
            r["status"] == "STOPPED" and not receipts(), "old operation not stopped"
        )
        require(
            any(
                e["kind"] == "task_progress" and e["data"]["status"] == "reconfirm"
                for e in r["events"]
            ),
            "reconfirm notice",
        )

    title = "营地野餐装备凭据核对政策" + uuid4().hex[:6]

    def revision(content):
        return dict(title=title, content=content, visibility="CUSTOMER")

    first = policy("", revision("营地野餐装备凭据核对，申请前核对整单实付金额。"))
    published = None
    try:
        policy(f"/{first}/publish")
        published = first
        original = preview()
        second = policy(
            f"/{first}/revise",
            revision(
                "营地野餐装备凭据核对，新版申请前请先核实订单状态并复核整单实付金额。"
            ),
        )
        policy(f"/{second}/publish")
        published = second
        blocked(original)
        print("policy revision: prior authorization stopped, zero applications")
        answer = ask(title + "，申请前要核对什么？")
        require(
            answer["status"] == "COMPLETED"
            and any(
                e["kind"] == "citations"
                and any(
                    str(item.get("policy_id")) == str(second)
                    for item in e["data"]["sources"]
                )
                for e in answer["events"]
            ),
            "missing current policy evidence",
        )
        print("newly published policy cited")
        expired = preview()
        require(
            expired[1]["policy_epoch"] > original[1]["policy_epoch"],
            "stale policy version",
        )
        expire(container, expired[1], oid, user)
        blocked(expired)
        print("expired preview: stopped, zero applications")
        fresh = preview()
        require(
            len({p["id"] for _, p in (original, expired, fresh)}) == 3,
            "operation reuse",
        )
        require(confirm(fresh)["status"] == "COMPLETED", "fresh confirmation failed")
        require(confirm(fresh)["status"] == "COMPLETED", "receipt replay failed")
        require(len(receipts()) == 1, "duplicate application")
        print("fresh confirmation and replay: one application")
    finally:
        if published is not None:
            policy(f"/{published}/withdraw")


def main():
    with locked(ROOT, STATE):
        owner, layout = load(ROOT, STATE)
        options = owner["options"]
        require_fixture(options)
        runtime.local_engine(STATE)
        current = runtime.resources(STATE, owner["project"])
        runtime.require_volumes(runtime._life(STATE), current)
        require(
            runtime._status(STATE, owner, layout, current)["ready"], "demo not ready"
        )
        container = mysql_id(current, owner["project"], options)
        with httpx.Client(
            base_url=f"http://127.0.0.1:{options['port']}", trust_env=False, timeout=20
        ) as client:
            run(client, container)


if __name__ == "__main__":
    main()
