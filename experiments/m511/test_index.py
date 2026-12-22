import sqlite3
import pytest
from .index import sync, search, documents


def test_add_edit_delete_and_encoder_failure_are_atomic():
    db = sqlite3.connect(":memory:")
    calls = []

    def encode(docs):
        calls.extend(docs)
        return [[1.0, 0.0] for d in docs]

    first = {"a": "茶", "b": "水"}
    assert sync(db, first, "v1", encode)[1] == 2
    assert sync(db, first, "v1", encode)[1] == 0
    assert calls == ["茶", "水"]
    vectors, changed = sync(db, {"a": "咖啡", "c": "杯子"}, "v1", encode)
    assert changed == 2 and set(vectors) == {"a", "c"}
    with pytest.raises(ValueError):
        sync(db, {"d": "茶具"}, "v2", lambda _: [[float("nan"), 0.0]])
    assert sync(db, {"a": "咖啡", "c": "杯子"}, "v1", encode)[1] == 0
    assert sync(db, {"a": "咖啡", "c": "杯子"}, "v2", encode)[1] == 2


def test_only_public_text_and_rank_fusion():
    docs = documents()
    assert len(docs) == 100 and "129.00" not in docs["远山 不锈钢保温杯"]
    subset = {
        f"产品{k}": f"产品{k} " + ("锅具" if k == 0 else "餐具") for k in range(7)
    }
    vec = {name: [1.0, 0.0] if name == "产品2" else [0.0, 1.0] for name in subset}
    result = search(
        "锅具",
        subset,
        vec,
        [1.0, 0.0],
        lambda q, rows: [0.8 if "产品4" in v else 0.1 for v in rows],
    )
    assert result["lexical"][0] == "产品0" and result["dense"][0] == "产品2"
    assert result["ranked"][0] == "产品4" and len(result["ranked"]) == 5


def test_reranking_preserves_two_dense_candidates_even_on_disagreement():
    docs = {str(i): str(i) for i in range(10)}
    vectors = {k: [1.0 - int(k) / 10, 0.0] for k in docs}
    r = search(
        "无词匹配",
        docs,
        vectors,
        [1.0, 0.0],
        lambda q, rows: [int(n) / 10 for n in rows],
    )
    assert r["ranked"][:3] == ["9", "8", "7"]
    assert set(r["ranked"][3:]) == {"0", "1"}
