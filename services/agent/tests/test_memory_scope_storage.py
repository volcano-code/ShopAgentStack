"""New preference scopes share the original SQLite revision, switch and purge."""

from concurrent.futures import ThreadPoolExecutor
from itertools import product
from threading import Barrier

import pytest

from shop_agent_stack import shopping_memory as memory
from shop_agent_stack.store import Store, StoreError


DAY = 86400
START = 1_800_000_000
DEFAULT = dict(recipient="self", category="水杯", scene="any")


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "now", lambda: START)
    return Store(tmp_path / "agent.sqlite")


def put(store, revision, *, action="save_scope", owner=11, **kwargs):
    fields = {}
    if action in ("save_scope", "delete_scope"):
        fields.update(DEFAULT)
    if action == "save_scope":
        fields.update(values=dict(style="可爱"), enabled=True, ttl_days=30)
    fields.update(kwargs)
    return memory.change(
        store, owner, dict(action=action, revision=revision, confirmed=True, **fields)
    )


def test_lazily_migrates_original_database_without_inference(store):
    with store.db() as db:
        db.execute("INSERT INTO shopping_memory_state VALUES (11, 2, 1)")
        db.execute(
            "INSERT INTO shopping_memory_items VALUES (11,'scene:desk','陶瓷',?)",
            (START + DAY,),
        )
        db.execute(
            "INSERT INTO shopping_memory_items VALUES (11,'category','水杯',?)",
            (START + DAY,),
        )
    before = memory.snapshot(store, 11)
    assert "scopes" not in before
    current = put(store, 2, category="背包", recipient="mother", scene="desk")
    assert current["items"] == before["items"] and current["scenes"] == before["scenes"]
    assert current["scopes"][0]["version"] == 3
    assert memory.snapshot(Store(store.path), 11) == current
    assert "scopes" not in memory.snapshot(store, 12)


def test_all_supported_scope_keys_are_distinct_and_withdrawal_is_precise(store):
    subjects = ("self", "father", "mother", "friend")
    categories = ("水杯", "背包", "台灯", "耳机", "键盘")
    contexts = ("desk", "commute", "hike", "any")
    for index, keys in enumerate(product(subjects, categories, contexts)):
        snapshot = put(store, index, recipient=keys[0], category=keys[1], scene=keys[2])
    assert len(snapshot["scopes"]) == 80
    expected = [
        s for s in snapshot["scopes"] if any(s[k] != v for k, v in DEFAULT.items())
    ]
    assert put(store, 80, action="delete_scope")["scopes"] == expected
    assert len(expected) == 79
    assert memory.snapshot(Store(store.path), 11)["scopes"] == expected


def test_expiry_of_old_and_new_entries_commits_before_stale_response(
    store, monkeypatch
):
    put(store, 0, action="save", values={"style": "复古"}, ttl_days=30)
    put(store, 1)
    put(store, 2, recipient="friend", ttl_days=90)
    monkeypatch.setattr(memory, "now", lambda: START + 30 * DAY)
    with pytest.raises(StoreError) as exc:
        put(store, 4)
    assert exc.value.code == 409
    live = memory.snapshot(store, 11)
    assert live["revision"] == 4 and not live["items"]
    assert [(s["recipient"], s["version"]) for s in live["scopes"]] == [("friend", 3)]
    assert put(store, 4)["revision"] == 5


@pytest.mark.parametrize("action", ["expired", "revoked"])
def test_scrub_values_and_never_restore_old_forms(store, monkeypatch, action):
    put(
        store, 0, values={"material": "玻璃", "avoid_material": "塑料", "style": "简约"}
    )
    if action == "expired":
        monkeypatch.setattr(memory, "now", lambda: START + 30 * DAY)
    else:
        put(store, 1, action="delete_scope")
    assert "scopes" not in memory.snapshot(store, 11)
    with pytest.raises(StoreError) as exc:
        put(store, 1)
    assert exc.value.code == 409
    with store.db() as db:
        record = db.execute(
            "SELECT * FROM shopping_memory_scopes WHERE member_id=11"
        ).fetchone()
        assert record["status"] == action and record["version"] == 2
        assert all(
            record[key] is None for key in ("material", "avoid_material", "style")
        )
    assert put(store, 2)["scopes"][0]["values"] == {"style": "可爱"}


def test_clear_covers_all_namespaces_and_only_its_owner(store):
    put(store, 0, recipient="father")
    put(store, 1, action="delete_scope", recipient="father")
    put(store, 2)
    put(store, 3, action="save", values={"material": "玻璃"})
    put(
        store,
        4,
        action="save_scene",
        scene="desk",
        material="玻璃",
        enabled=True,
        ttl_days=30,
    )
    other = put(store, 0, owner=12)
    current = put(store, 5, action="clear")
    assert current == dict(enabled=True, revision=6, options=memory.OPTIONS, items=[])
    assert memory.snapshot(store, 12) == other
    with store.db() as db:
        assert not db.execute(
            "SELECT 1 FROM shopping_memory_scopes WHERE member_id=11"
        ).fetchall()


@pytest.mark.parametrize(
    "contender", ["save_scope", "delete_scope", "save", "set_enabled", "clear"]
)
def test_same_revision_allows_only_one_writer(store, contender):
    put(store, 0)
    barrier = Barrier(2)

    def write(action, extra):
        barrier.wait(timeout=5)
        try:
            return put(store, 1, action=action, **extra)
        except StoreError as exc:
            return exc.code

    fields = {
        "save": dict(values=dict(material="玻璃")),
        "set_enabled": dict(enabled=False),
    }
    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(write, "save_scope", dict(values=dict(style="运动")))
        b = pool.submit(write, contender, fields.get(contender, {}))
        results = [a.result(), b.result()]
    assert results.count(409) == 1
    assert memory.snapshot(store, 11) in results
    assert memory.snapshot(store, 11)["revision"] == 2


def test_corrupt_scope_returns_no_arbitrary_data_and_can_be_cleared(store):
    put(store, 0)
    with store.db() as db:
        db.execute("UPDATE shopping_memory_scopes SET style='private-value'")
    with pytest.raises(StoreError) as exc:
        memory.snapshot(store, 11)
    assert exc.value.code == 503 and "private-value" not in str(exc.value)
    assert "scopes" not in memory.snapshot(store, 12)
    assert "scopes" not in put(store, 1, action="clear")


def test_scope_and_revision_rollback_together(store):
    old = put(store, 0)
    with store.db() as db:
        db.execute("""CREATE TRIGGER failed_revision BEFORE UPDATE ON shopping_memory_state
                     BEGIN SELECT RAISE(ABORT,'test-rollback'); END""")
    with pytest.raises(StoreError) as exc:
        put(store, 1, action="delete_scope")
    assert exc.value.code == 503
    assert memory.snapshot(store, 11) == old
