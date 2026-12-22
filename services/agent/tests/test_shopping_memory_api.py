"""Owner-scoped shopping preferences on real SQLite and the ASGI app, no models."""
import asyncio
import sqlite3
import sys
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from shop_agent_stack import app, shopping_memory as memory
from shop_agent_stack.business import BusinessError
from shop_agent_stack.store import Store

OWNER = {"Authorization": "Bearer synthetic-owner"}
OTHER = {"Authorization": "Bearer synthetic-other"}
PATH = "/shopping-memory"
PREVIEW = PATH + "/preview"
START = 1_800_000_000
DAY = 86400


def command(revision=0, action="save", **fields):
    if action == "save":
        fields.setdefault("values", {"material": "玻璃"})
    return dict(action=action, confirmed=True, revision=revision, **fields)


@pytest.fixture
def store(tmp_path, monkeypatch):
    db = Store(tmp_path / "agent.sqlite")

    async def identity(token):
        if token not in (OWNER["Authorization"], OTHER["Authorization"]):
            raise BusinessError("登录失效", 401)
        return {"memberId": 10 if token == OWNER["Authorization"] else 20,
                "executionToken": "private-synthetic-execution"}

    monkeypatch.setattr(app, "store", db, raising=False)
    monkeypatch.setattr(app, "identity", identity)
    monkeypatch.setattr(memory, "now", lambda: START)
    return db


@pytest.fixture
def api(store):
    # No lifespan. This test owns the SQLite store and does not read deployment secrets.
    client = TestClient(app.app, headers=OWNER)
    yield client
    client.close()


def test_disabled_by_default_no_implicit_backfill_and_owner_isolation(api, store):
    session = store.new_session(10)
    store.create_run(session["id"], 10, "synthetic-request", "希望记住喜欢不锈钢", "fixture")
    initial = api.get(PATH)
    assert initial.headers["cache-control"] == "no-store"
    assert initial.json() == {"enabled": False, "revision": 0, "items": [], "options": memory.OPTIONS}
    result = api.post(PATH, json=command(enabled=True))
    assert result.headers["cache-control"] == "no-store"
    expected = dict(initial.json(), enabled=True, revision=1, items=[
        {"key": "material", "value": "玻璃", "expires_at": START + 90 * DAY}])
    assert result.json() == expected == api.get(PATH).json()
    assert api.get(PATH, headers=OTHER).json() == initial.json()
    assert api.post(PATH, headers=OTHER, json=command(1, "clear")).status_code == 409
    api.post(PATH, headers=OTHER, json=command(values={"material": "木质"})).raise_for_status()
    assert api.get(PATH).json() == expected
    assert api.post(PATH, json=command(1, action="clear", member_id=20)).status_code == 400
    assert api.get(PATH, headers=OTHER).json()["items"][0]["value"] == "木质"


@pytest.mark.parametrize(("method", "path", "body"), [
    ("GET", PATH, None), ("POST", PATH, command()), ("POST", PREVIEW, {"message": "玻璃"})])
def test_requires_identity(method, path, body, store):
    response = TestClient(app.app).request(method, path, json=body)
    assert response.status_code == 401
    assert memory.snapshot(store, 10)["revision"] == 0


def test_save_delete_disable_reenable_and_clear(api, store):
    result = api.post(PATH, json=command(values={"material": "玻璃", "avoid_material": "塑料"},
                                         ttl_days=180)).json()
    assert not result["enabled"] and len(result["items"]) == 2
    assert all(item["expires_at"] == START + 180 * DAY for item in result["items"])
    assert api.post(PATH, json=command(1, "set_enabled", enabled=True)).json()["enabled"]
    disabled = api.post(PATH, json=command(2, "set_enabled", enabled=False)).json()
    assert not disabled["enabled"] and disabled["items"] == result["items"]
    saved = api.post(PATH, json=command(3, values={"material": "木质", "style": "运动"})).json()
    assert not saved["enabled"] and len(saved["items"]) == 3
    deleted = api.post(PATH, json=command(4, "delete", key="style")).json()
    assert {v["key"]: v["value"] for v in deleted["items"]} == {
        "material": "木质", "avoid_material": "塑料"}
    restarted = Store(store.path)
    assert memory.snapshot(restarted, 10) == deleted
    assert memory.change(restarted, 10, command(5, "set_enabled", enabled=True))["items"] == deleted["items"]
    cleared = api.post(PATH, json=command(6, "clear")).json()
    assert cleared["revision"] == 7 and cleared["items"] == [] and cleared["enabled"]
    assert memory.snapshot(Store(store.path), 10) == cleared


@pytest.mark.parametrize("bad", [
    {}, {"action": "clear", "revision": 0}, command() | {"confirmed": False},
    command() | {"confirmed": "true"}, command() | {"confirmed": 1},
    command() | {"revision": False}, command() | {"revision": 0.0}, command(-1),
    command(values={}), command(values=[]), command(values={"material": ["玻璃"]}),
    command(values={"category": "玻璃"}), command(values={"style": " 可爱"}),
    command(values={"style": "可爱", "price": "10"}), command(values={"token": "synthetic-secret"}),
    command(ttl_days=30.0), command(ttl_days="30"), command(ttl_days=365),
    command(enabled=1), command(action="set_enabled"), command(action="set_enabled", enabled=0),
    command(action="clear", values={"style": "运动"}), command(action="delete", key="temperature"),
    command(action="delete", key="style", enabled=True), command(action="upsert"),
    command(values={"material": "陶瓷", "avoid_material": "陶瓷"}),
])
def test_action_and_value_whitelists_are_strict(api, bad):
    before = api.get(PATH).json()
    response = api.post(PATH, json=bad)
    assert response.status_code == 400 and "synthetic-secret" not in response.text
    assert api.get(PATH).json() == before


def test_conflicting_existing_material_rejects_all_changes(api):
    saved = api.post(PATH, json=command()).json()
    conflict = command(1, values={"style": "复古", "avoid_material": "玻璃"}, enabled=True)
    assert api.post(PATH, json=conflict).status_code == 400
    assert api.get(PATH).json() == saved
    swapped = command(1, values={"avoid_material": "玻璃", "material": "陶瓷"})
    assert len(api.post(PATH, json=swapped).json()["items"]) == 2


@pytest.mark.asyncio
async def test_concurrent_writes_from_two_clients_only_one_can_win(store):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app),
                                 base_url="http://test", headers=OWNER) as client:
        responses = await asyncio.gather(*(
            client.post(PATH, json=command(values={"style": style})) for style in ["运动", "可爱"]))
        assert sorted(r.status_code for r in responses) == [200, 409]
        winner = next(r.json() for r in responses if r.status_code == 200)
        assert winner["revision"] == 1 and (await client.get(PATH)).json() == winner
        for stale in [command(), command(0, "delete", key="style"), command(0, "clear"),
                      command(0, "set_enabled", enabled=True)]:
            assert (await client.post(PATH, json=stale)).status_code == 409
        assert (await client.get(PATH)).json() == winner


@pytest.mark.parametrize("op", ["read", "write"])
def test_ttl_boundary_invalidates_older_form_and_prevents_revival(api, store, monkeypatch, op):
    api.post(PATH, json=command(ttl_days=30, enabled=True)).raise_for_status()
    api.post(PATH, json=command(1, values={"category": "耳机"})).raise_for_status()
    monkeypatch.setattr(memory, "now", lambda: START + 30 * DAY - 1)
    assert len(api.get(PATH).json()["items"]) == 2
    monkeypatch.setattr(memory, "now", lambda: START + 30 * DAY)
    if op == "read":
        assert api.get(PATH).json()["revision"] == 3
    assert api.post(PATH, json=command(2)).status_code == 409
    after = api.get(PATH).json()
    assert after["revision"] == 3 and after["enabled"]
    assert after["items"] == [{"key": "category", "value": "耳机", "expires_at": START + 90 * DAY}]
    monkeypatch.setattr(memory, "now", lambda: START)
    assert memory.snapshot(Store(store.path), 10) == after
    assert api.post(PATH, json=command(3, values={"avoid_material": "玻璃"})).status_code == 200


@pytest.mark.parametrize("proposed", [{}, {"style": "复古"}])
def test_preview_only_sends_current_message_and_does_not_echo_or_persist(
        api, store, monkeypatch, caplog, proposed):
    seen = []

    def propose(message):
        seen.append(message)
        return proposed

    monkeypatch.setitem(sys.modules, "shop_agent_stack.memory_context", SimpleNamespace(propose=propose))
    initial = api.get(PATH).json()
    raw = "private-synthetic-chat 复古"
    result = api.post(PREVIEW, json={"message": raw})
    assert result.headers["cache-control"] == "no-store"
    assert seen == [raw] and result.json() == dict(initial, proposed=proposed)
    for body in [{"message": raw, "member_id": 1}, {"message": 10}, {"message": "x" * 2001}]:
        assert api.post(PREVIEW, json=body).status_code == 422
    assert seen == [raw] and api.get(PATH).json() == initial
    with store.db() as db:
        dump = "\n".join(db.iterdump())
    for private in (raw, "private-synthetic-execution"):
        assert private not in result.text + dump + caplog.text


def test_storage_failure_rolls_back_and_redacts(api, store, caplog):
    with store.db() as db:
        db.execute("""CREATE TRIGGER fail_after_write AFTER INSERT ON shopping_memory_items
                      WHEN NEW.key='style' BEGIN SELECT RAISE(ABORT,'private-database-error'); END""")
    body = command(values={"material": "玻璃", "style": "简约"}, enabled=True)
    result = api.post(PATH, json=body)
    assert result.status_code == 503
    assert api.get(PATH).json() == {"enabled": False, "revision": 0, "items": [], "options": memory.OPTIONS}
    assert "private-database-error" not in result.text + caplog.text


def test_storage_query_failure_never_returns_untrusted_values(api, store, monkeypatch, caplog):
    def broken():
        raise sqlite3.OperationalError("private-storage-path")

    monkeypatch.setattr(store, "db", broken)
    for result in (api.get(PATH), api.post(PATH, json=command())):
        assert result.status_code == 503
        assert "private-storage-path" not in result.text + caplog.text


def test_expiration_requires_refresh_even_when_caller_guesses_next_revision(api, monkeypatch):
    api.post(PATH, json=command(ttl_days=30)).raise_for_status()
    monkeypatch.setattr(memory, "now", lambda: START + 30 * DAY)
    assert api.post(PATH, json=command(2)).status_code == 409
    assert api.get(PATH).json()["items"] == []


def test_unsafe_preview_or_corrupt_row_cannot_echo_arbitrary_text(api, store, monkeypatch, caplog):
    private = "private-value"
    fake = SimpleNamespace(propose=lambda _: {"material": private})
    monkeypatch.setitem(sys.modules, "shop_agent_stack.memory_context", fake)
    preview = api.post(PREVIEW, json={"message": ""})
    assert preview.status_code == 200 and preview.json()["proposed"] == {}
    api.post(PATH, json=command()).raise_for_status()
    with store.db() as db:
        db.execute("UPDATE shopping_memory_items SET value=? WHERE member_id=10", (private,))
    read = api.get(PATH)
    assert read.status_code == 503
    assert private not in preview.text + read.text + caplog.text
    assert api.get(PATH, headers=OTHER).status_code == 200
    assert api.post(PATH, json=command(1, "clear")).json()["items"] == []


def test_unrecognized_auth_result_never_selects_another_account(api, monkeypatch):
    api.post(PATH, json=command()).raise_for_status()

    async def invalid_identity(_):
        return {"memberId": "10"}

    monkeypatch.setattr(app, "identity", invalid_identity)
    result = api.get(PATH)
    assert result.status_code == 401 and "玻璃" not in result.text


def test_scopes_replace_only_the_confirmed_target_and_stay_private(api, store):
    target = dict(recipient="father", category="水杯", scene="commute")
    options = dict(enabled=True, ttl_days=30)
    values = dict(material="玻璃", avoid_material="塑料")
    first = api.post(PATH, json=command(0, "save_scope", **target, **options, values=values))
    assert first.status_code == 200
    assert first.headers["cache-control"] == "no-store"
    assert first.json()["scopes"] == [
        dict(target, version=1, confirmed=True, source="manual",
             expires_at=START + 30 * DAY, values=values)
    ]
    assert first.json()["items"] == []
    assert "scopes" not in api.get(PATH, headers=OTHER).json()
    assert api.post(PATH, headers=OTHER, json=command(1, "delete_scope", **target)).status_code == 409
    preview = api.post(PREVIEW, json={"message": "本次给朋友买背包"})
    assert preview.json()["scopes"] == first.json()["scopes"]
    changed = api.post(PATH, json=command(1, "save_scope", **target, **options,
                                          values={"style": "运动"})).json()
    assert changed["scopes"][0]["values"] == {"style": "运动"}
    assert changed["scopes"][0]["version"] == 2
    off = api.post(PATH, json=command(2, "set_enabled", enabled=False)).json()
    assert not off["enabled"] and off["scopes"] == changed["scopes"]
    deleted = api.post(PATH, json=command(3, "delete_scope", **target)).json()
    assert deleted["revision"] == 4 and "scopes" not in deleted and not deleted["enabled"]
    assert memory.snapshot(Store(store.path), 10) == deleted


@pytest.mark.parametrize("override", [
    dict(confirmed=1), dict(confirmed=False), dict(revision=True), dict(member_id=20),
    dict(source="manual"), dict(version=1), dict(enabled=1), dict(enabled=False),
    dict(ttl_days=30.0), dict(ttl_days=1), dict(scene="work"), dict(scene=[]),
    dict(recipient="Test private name"), dict(recipient={"father": 1}),
    dict(category="礼品"), dict(values={}), dict(values=["爱好"]),
    dict(values={"material": "玻璃", "avoid_material": "玻璃"}),
    dict(values={"category": "水杯"}), dict(values={"price": "99"}),
    dict(values={"stock": "8"}), dict(values={"confirmation_token": "private-test"}),
    dict(values={"style": "Test private name"}), dict(message="Test private name"),
    dict(action="delete_scope"), dict(action="save"), dict(action="clear"),
])
def test_scoped_api_is_allowlisted(api, store, override):
    base = command(0, "save_scope", recipient="self", category="台灯", scene="desk",
                   enabled=True, ttl_days=90, values={"style": "简约"})
    result = api.post(PATH, json=base | override)
    assert result.status_code == 400
    assert api.get(PATH).json()["revision"] == 0
    with store.db() as db:
        text = result.text + "\n".join(db.iterdump())
    assert "private-test" not in text and "Test private name" not in text
