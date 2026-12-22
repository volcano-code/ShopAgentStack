"""No Docker or browser needed to exercise disposable SKU fixture safeguards."""

import json
import sqlite3

import pytest

from tools.shop_e2e import m62r_sku as sku


@pytest.fixture
def options():
    return dict(
        fixture=True,
        seed_import=True,
        product_recall=True,
        local_planner=True,
        local_shopping=True,
        model_network=False,
        port=18081,
    )


@pytest.mark.parametrize(
    "key",
    [
        "fixture",
        "seed_import",
        "product_recall",
        "local_planner",
        "local_shopping",
        "model_network",
    ],
)
def test_reject_non_disposable_options(options, key):
    sku.require_fixture(options)
    options[key] = not options[key]
    with pytest.raises(ValueError):
        sku.require_fixture(options)


def test_requires_matching_mysql_volume_and_loopback_port(options):
    project = "shop-demo-" + "1" * 32

    def container(name):
        return {"Id": name, "Config": {"Labels": {"com.docker.compose.service": name}}}

    mysql = dict(
        container("mysql"),
        Mounts=[dict(Type="volume", Name=project + "_mysql_data", Destination="/var/lib/mysql")],
    )
    port = dict(HostIp="127.0.0.1", HostPort="18081")
    web = dict(container("web"), NetworkSettings={"Ports": {"80/tcp": [port]}})
    current = {"container": [mysql, web]}
    assert sku.mysql_id(current, project, options) == "mysql"
    for wrong in [dict(HostIp="0.0.0.0"), dict(HostPort="18082")]:
        web["NetworkSettings"]["Ports"]["80/tcp"] = [dict(port, **wrong)]
        with pytest.raises(ValueError):
            sku.mysql_id(current, project, options)
    web["NetworkSettings"]["Ports"]["80/tcp"] = [port]
    mysql["Mounts"][0]["Name"] = "different_mysql_data"
    with pytest.raises(ValueError):
        sku.mysql_id(current, project, options)


@pytest.fixture
def db():
    # Exercise the exact setup/check/teardown SQL on disposable in-memory rows.
    conn = sqlite3.connect(":memory:", isolation_level=None)
    try:
        conn.executescript("""
            CREATE TABLE pms_product(id INTEGER PRIMARY KEY, name, product_sn,
                                     publish_status, delete_status, price);
            CREATE TABLE pms_sku_stock(id INTEGER PRIMARY KEY, product_id, sku_code COLLATE NOCASE,
                        price, stock, lock_stock, sp_data, low_stock, pic, sale, promotion_price);
            INSERT INTO pms_product VALUES
              (10043,'笔立 金属笔筒','SHOP_AGENT_STACK-LIFE-PEN-CUP',1,0,35);
            INSERT INTO pms_sku_stock(id,product_id,sku_code,price,stock,lock_stock) VALUES
              (10043,10043,'SHOP_AGENT_STACK-LIFE-PEN-CUP-STD',35,180,0),
              (9040,9040,'other',10,2,0);
        """)
        yield conn
    finally:
        conn.close()


def query(db, sql):
    row = db.execute(sql).fetchone()
    return row[0] if row else ""


def test_no_writes_on_preexisting_rows(db):
    db.execute("INSERT INTO pms_sku_stock(id,product_id) VALUES(9041, 42)")
    before = db.total_changes
    with pytest.raises(ValueError), sku.temporary_variants(lambda sql: query(db, sql)):
        pytest.fail("unexpected browser step")
    assert db.total_changes == before


@pytest.mark.parametrize("failure", ["none", "insert", "browser"])
def test_exact_cleanup_even_after_failure(db, failure):
    original = list(db.execute("SELECT * FROM pms_sku_stock"))

    def execute(sql):
        result = query(db, sql)
        if failure == "insert" and sql.startswith("INSERT"):
            raise RuntimeError("insert")  # The transaction committed, but the reply was lost.
        return result

    def attempt():
        with sku.temporary_variants(execute):
            rows = db.execute(
                "SELECT id,price,stock-lock_stock,sp_data FROM pms_sku_stock "
                "WHERE product_id=10043 AND id<>10043 ORDER BY id"
            )
            assert [(i, p, n, json.loads(data)[0]["value"]) for i, p, n, data in rows] == [
                (9041, 36.01, 2, "黑色"),
                (9042, 31.50, 1, "白色"),
                (9043, 29.99, 0, "红色"),
            ]
            if failure == "browser":
                raise RuntimeError("browser")

    if failure == "none":
        attempt()
    else:
        with pytest.raises(RuntimeError, match=failure):
            attempt()
    assert list(db.execute("SELECT * FROM pms_sku_stock")) == original


@pytest.mark.parametrize(
    "change", ["sku_code='someone-else'", "product_id=42", "sku_code=lower(sku_code)"]
)
def test_replaced_row_is_never_deleted_or_reported_as_restored(db, change):
    with pytest.raises(ValueError, match="restoration"):
        with sku.temporary_variants(lambda sql: query(db, sql)):
            db.execute("UPDATE pms_sku_stock SET " + change + " WHERE id=9041")
    assert list(db.execute("SELECT id FROM pms_sku_stock ORDER BY id")) == [(9040,), (9041,), (10043,)]
