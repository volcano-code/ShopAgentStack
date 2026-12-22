"""Run the multi-SKU browser regression only on this checkout's disposable M6.2R demo."""

import argparse
from contextlib import contextmanager
import json
import secrets
import subprocess

from tools.shop_demo import runtime
from tools.shop_demo.state import ROOT, load, locked

STATE = ROOT / ".local/m62r-demo"
# IDs below the reviewed seed range avoid advancing AUTO_INCREMENT. No existing
# product, stock, reservation or price is edited. No cart or order is needed.
VARIANTS = (
    (9041, "黑色", "36.01", 3, 1),
    (9042, "白色", "31.50", 1, 0),
    (9043, "红色", "29.99", 1, 1),
)
CHECK = """SELECT JSON_OBJECT(
    'seed',(SELECT COUNT(*) FROM pms_product p JOIN pms_sku_stock s
            ON s.product_id=p.id AND s.id=10043 WHERE p.id=10043
            AND p.product_sn='SHOP_AGENT_STACK-LIFE-PEN-CUP' AND p.name='笔立 金属笔筒'
            AND p.publish_status=1 AND p.delete_status=0 AND p.price=35
            AND s.sku_code='SHOP_AGENT_STACK-LIFE-PEN-CUP-STD' AND s.price=35
            AND s.stock=180 AND s.lock_stock=0),
    'count',(SELECT COUNT(*) FROM pms_sku_stock WHERE product_id=10043),
    'existing',(SELECT COUNT(*) FROM pms_sku_stock WHERE id IN (9041,9042,9043)),
    'baseline',(SELECT JSON_ARRAY(id,product_id,sku_code,price,stock,low_stock,pic,
                       sale,promotion_price,lock_stock,sp_data) FROM pms_sku_stock WHERE id=10043)
);"""


def require_fixture(options):
    if options.get("model_network") is not False or not all(
        options.get(flag) is True
        for flag in ("fixture", "seed_import", "local_planner", "local_shopping", "product_recall")
    ):
        raise ValueError("M6.2R requires the isolated seeded local-shopping fixture")


def mysql_id(current, project, options):
    # runtime.resources already checks both project labels on all containers and volumes.
    def service(name):
        (item,) = (
            row
            for row in current["container"]
            if row["Config"]["Labels"]["com.docker.compose.service"] == name
        )
        return item

    binding = service("web")["NetworkSettings"]["Ports"]["80/tcp"]
    if binding != [{"HostIp": "127.0.0.1", "HostPort": str(options["port"])}]:
        raise ValueError("unexpected web port")
    db = service("mysql")
    (mount,) = (m for m in db["Mounts"] if m["Destination"] == "/var/lib/mysql")
    if mount["Type"] != "volume" or mount["Name"] != project + "_mysql_data":
        raise ValueError("unexpected MySQL volume")
    return db["Id"]


@contextmanager
def temporary_variants(execute):
    before = json.loads(execute(CHECK))
    if (before["seed"], before["count"], before["existing"]) != (1, 1, 0):
        raise ValueError("expected untouched synthetic pen cup and unused SKU IDs")
    tag = secrets.token_hex(16)
    values, cleanup = [], []
    for identifier, color, price, stock, locked_stock in VARIANTS:
        code = f"M62R-{tag}-{identifier}"
        data = json.dumps([dict(key="颜色", value=color)], ensure_ascii=False)
        values.append(f"({identifier},10043,'{code}',{price},{stock},{locked_stock},'{data}')")
        # sku_code uses a case-insensitive collation; compare the exact bytes.
        cleanup.append(f"(id={identifier} AND HEX(sku_code)=HEX('{code}'))")
    try:
        execute(
            "INSERT INTO pms_sku_stock(id,product_id,sku_code,price,stock,lock_stock,sp_data) "
            "VALUES " + ",".join(values) + ";"
        )
        if json.loads(execute(CHECK)) != dict(before, count=4, existing=3):
            raise ValueError("SKU fixture preparation failed")
        yield
    finally:
        # The nonce also scopes cleanup if the insert committed before a timeout.
        execute("DELETE FROM pms_sku_stock WHERE product_id=10043 AND (" + " OR ".join(cleanup) + ");")
        if json.loads(execute(CHECK)) != before:
            raise ValueError("SKU restoration check failed")
        print("M62R verified original SKU and removal of temporary rows", flush=True)


def run(channel):
    with locked(ROOT, STATE):
        owner, spec = load(ROOT, STATE)
        options, project = owner["options"], owner["project"]
        require_fixture(options)
        runtime.local_engine(STATE)
        current = runtime.resources(STATE, project)
        life = runtime._life(STATE)
        runtime.require_volumes(life, current)
        status = runtime._status(STATE, owner, spec, current)
        if not life.get("volumes") or life["phase"] != "ready" or not status["ready"]:
            raise ValueError("M6.2R demo is not ready")
        container = mysql_id(current, project, options)

        def execute(sql):
            return runtime.command(
                STATE,
                "m62r-sku",
                [
                    *runtime.DOCKER,
                    "exec",
                    "-i",
                    container,
                    "sh",
                    "-c",
                    'MYSQL_PWD="$MYSQL_PASSWORD" mysql --default-character-set=utf8mb4 '
                    "-ushop_agent_stack -Dshop_agent_stack --batch --skip-column-names --raw",
                ],
                input_text=sql,
                timeout=30,
            )

        env = dict(
            runtime.environment(),
            SHOP_E2E_STATE=str(STATE),
            SHOP_E2E_URL=status["url"],
            SHOP_E2E_PRODUCT_RECALL="true",
            SHOP_E2E_M62R_SKU="true",
            SHOP_E2E_BROWSER_CHANNEL=channel,
        )
        with temporary_variants(execute):
            subprocess.run(
                [
                    "./node_modules/.bin/playwright",
                    "test",
                    "--config=playwright.business.config.ts",
                    "--grep",
                    "M62R",
                    "--reporter=list",
                    "--output",
                    str(STATE / "private-browser-m62r"),
                ],
                check=True,
                env=env,
                cwd=ROOT / "apps/web",
                timeout=360,
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--channel", choices=["chrome", "chromium"], default="chromium")
    run(parser.parse_args().channel)
