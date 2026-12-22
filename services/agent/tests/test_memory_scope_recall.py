"""Check the information that actually reaches the provider and the next turn."""
from copy import deepcopy
import json

import pytest

from shop_agent_stack import context, context_budget, memory_context, runtime, shopping_memory as memory
from shop_agent_stack.memory_recall import MemoryRecall, rank
from shop_agent_stack.store import Store
from shop_agent_stack.supervisor_plan import plan_for, project
from test_runtime import setup_runtime


def change(store, action="save_scope", **fields):
    if action in ("save_scope", "delete_scope"):
        fields = {"recipient": "self", "category": "背包", "scene": "any", **fields}
    if action == "save_scope":
        fields.update(enabled=True, ttl_days=30)
    return memory.change(store, 1, dict(action=action, confirmed=True,
                        revision=memory.snapshot(store, 1)["revision"], **fields))


@pytest.fixture
def store(tmp_path):
    db = Store(str(tmp_path / "test.db"))
    change(db, "save", values={"material":"玻璃", "style":"复古"})
    change(db, values={"style":"简约"})
    change(db, recipient="father", values={"style":"运动", "material":"木质"})
    change(db, recipient="friend", values={"style":"可爱"})
    change(db, recipient="father", scene="commute", values={"style":"简约"})
    return db


@pytest.mark.parametrize("text,expected", [
    ("给我挑个背包", {"material":"玻璃", "style":"简约"}),
    ("给爸爸推荐一个通勤背包", {"style":"简约", "material":"木质"}),
    ("我爸坐地铁用，推荐一个背包", {"style":"简约", "material":"木质"}),
    ("爸爸想买个复古的背包", {"material":"木质"}),
    ("给朋友推荐背包", {"style":"可爱"}),
    ("送给妈妈，推荐一个背包", {}),
    ("我跟爸爸都想买背包", {}),
    ("买背包送给小王", {}),
    ("给爸爸和同事买背包", {}),
    ("爸妈想买背包", {}),
    ("给女朋友买背包", {}),
    ("帮她买背包", {}),
    ("给老爸买背包和键盘", {}),
    ("给父亲选一个背包，本次跳过购物偏好", {}),
    ("给爸爸选一个背包，这次只用塑料", {"style":"运动"}),
])
def test_boundaries(store, text, expected):
    before = memory.snapshot(store, 1)
    actual, meta = MemoryRecall(store).recall(1, text)
    assert actual == expected
    assert not any(v in str(meta) for v in (*expected.values(), "father", "爸爸", "背包"))
    assert memory.snapshot(store, 1) == before


def test_task_conflict_and_no_self_inheritance(store):
    task = {"facts":{"usage":{"quote":"这是给爸爸用的"}}}
    recall = MemoryRecall(store).recall
    assert not recall(1, "帮妈妈买个背包", task=task)[0]
    assert recall(1, "帮忙挑一个背包", task=task)[0] == {"style":"运动","material":"木质"}
    assert not memory_context.propose("请记住我爸喜欢运动风格")
    plan = plan_for("帮爸爸推荐一款水杯")
    assert not project({"material":"玻璃"}, plan, {})


def test_dont_revive_withdrawn_preferences_from_history():
    prior = {**context.empty(), "shopping_preferences":{"style":"复古"}}
    msgs = [{"role":"system","content":"system"},{"role":"user","content":"给妈妈买背包"},
            {"role":"assistant","content":"那就选复古款。"},{"role":"user","content":"推荐水杯"}]
    packed, info = context_budget.pack(msgs, prior, {})
    assert "复古" not in str(packed) and info["parts"]["history"] == 0
    assert "shopping_preferences" in prior


def test_mode_off_does_not_read(store, monkeypatch):
    monkeypatch.setenv("SHOP_AGENT_STACK_RECALL", "none")
    monkeypatch.setattr(memory, "snapshot", lambda *_: pytest.fail("unexpected profile read"))
    assert memory_context.for_run(store, 1, {}, "推荐背包", True)[0] == {}


def test_structural_fallback_and_concurrent_revocation(store):
    query = "给父亲挑个通勤背包"

    def fail(*args):
        raise OSError("unavailable")

    hints, info = MemoryRecall(store, rank=fail).recall(1, query)
    assert info["fallback"] and hints == {"style":"简约", "material":"木质"}

    def revoke(*args):
        change(store, "delete_scope", recipient="father", scene="commute")
        return rank(*args)

    hints, info = MemoryRecall(store, rank=revoke).recall(1, query)
    assert info["fallback"] and hints == {"style":"运动", "material":"木质"}


@pytest.mark.asyncio
async def test_runtime_only_projects_to_the_right_request(tmp_path, monkeypatch):
    store, _ = setup_runtime(tmp_path, monkeypatch)
    change(store, recipient="mother", values={"style":"可爱"})
    captured = []

    async def capture(provider, messages, *args, **kwargs):
        captured.append(deepcopy(messages))
        return {"role":"assistant","content":"请确认容量。"}, {}

    monkeypatch.setattr(runtime.providers, "complete", capture)
    for message in ("给妈妈推荐背包", "给爸爸推荐背包", "给妈妈推荐背包，这次选复古"):
        sid = store.new_session(1)["id"]
        rid, _ = store.create_run(sid, 1, "new", message, "fixture")
        await runtime.execute(store, store.run(rid, 1), 1, "synthetic-grant")
        assert "可爱" not in str(store.events(rid)) + str(store.task_context(sid, 1))
    assert json.loads(captured[0][-2]["content"].split("\n", 1)[1])["shopping_preferences"] == {"style":"可爱"}
    assert len(captured) == 3 and "可爱" not in str(captured[1:])


@pytest.mark.parametrize("query", [
    "给我外公推荐背包", "给我侄子买背包", "帮我媳妇买个背包",
    "给爸爸和小王买背包", "推荐背包送给爸爸和我", "给爸爸推荐背包防雨罩",
    "给爸爸推荐背包，别参考我的长期购物偏好", "给我女儿推荐一个背包",
    "推荐给我爸和舅舅的背包", "给我家孩子选一个背包", "送给我同事的背包，推荐下",
])
def test_ambiguous_or_unrelated_scopes(store, query):
    assert not MemoryRecall(store).recall(1, query)[0]


@pytest.mark.parametrize("mode", ["structured", "combined"])
def test_multiple_uses_and_recipient_change(store, mode):
    read = MemoryRecall(store).recall
    task = {"facts":{"usage":{"quote":"爸爸平时用"}}}
    assert not read(1, "给我推荐背包，我用", mode=mode, task=task)[0]
    assert read(1, "给爸爸买背包，通勤和工位都用", mode=mode)[0]["style"] == "运动"
    assert read(1, "给爸爸买背包，这次样式不限", mode=mode)[0] == {"material":"木质"}
    assert "style" not in read(1, "给爸爸买个坐地铁用的背包", mode="structured")[0]
    assert read(1, "爸爸坐地铁，帮他挑个背包", mode="combined")[0]["style"] == "简约"
    assert not read(1, "爸爸坐地铁，帮她挑个背包", mode=mode)[0]


def test_followup_without_recipient_never_inherits_self(store):
    task = context.observe_products(context.empty(), [{"id":42,"name":"中性背包"}])
    read = MemoryRecall(store).recall
    for text in ("换一款便宜点的背包","换一款","还有别的吗","再推荐两款背包"):
        assert not read(1, text, task=task)[0]
    assert read(1, "给自己换一款背包", task=task)[0]["style"] == "简约"


def test_public_cue_inventory_matches_frozen_embeddings():
    from shop_agent_stack import memory_scope, memory_vectors
    assert set(memory_scope.CUES) == {k[4:] for k in memory_vectors.VECTORS if k.startswith("cue:")}


@pytest.mark.parametrize("query", ["再推荐一款水杯", "推荐其他水杯", "再推荐一款便宜的水杯"])
def test_supervisor_sanitization_cannot_restore_self_on_followup(store, query):
    task = context.observe_products(context.empty(), [{"id":42,"name":"中性水杯"}])
    plan = plan_for(query, task)
    assert not memory_context.for_run(store, 1, task, plan.shopping_query, True)[0]
    personal = plan_for("给我自己" + query, task)
    assert memory_context.for_run(store, 1, task, personal.shopping_query, True)[0]["style"] == "复古"
