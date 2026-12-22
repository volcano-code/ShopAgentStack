"""Offline retrieval contract checks. No model weights, network or Milvus needed."""
from itertools import combinations
import json
from pathlib import Path

import pytest

from scripts.evaluate_m3_retrieval import (
    CONFIG, ROOT, Experiment, bounded_search, gold_for, load_drafts, model_path, sort_scores, summarize,
)
from shop_agent_stack.policy_queries import queries_for_topics
from shop_agent_stack.skills import RULES, activated_topics, policy_topics


@pytest.fixture(scope="module")
def lexical():
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    return Experiment(load_drafts(ROOT / config["corpus"]), config, dense=None)


def test_topic_queries_are_bounded_and_cover_the_published_skill(lexical):
    topics = tuple(rule.topic for rule in RULES)
    for length in range(1, len(topics) + 1):
        for subset in combinations(topics, length):
            queries = queries_for_topics(subset)
            assert len(set(queries)) == 2
            assert queries == queries_for_topics(tuple(reversed(subset)))
            for phrase in queries:
                assert 0 < len(phrase) <= 500
                top = lexical.bm25(phrase)[:5]
                assert set(subset) <= set(activated_topics(lexical.hits[k] for k in top))
    for topics in ((), ("partial_refund", "unrecognized")):
        with pytest.raises(ValueError):
            queries_for_topics(topics)


def test_search_has_no_access_to_the_grading_labels(lexical):
    question = "我有两笔订单，想合并各退一件，能按标价退吗？"
    needed = policy_topics(question)
    assert len(needed) == 3
    attempts = []

    def search(query):
        attempts.append(query)
        if len(attempts) == 1:
            return ["POL-001-C1", "POL-012-C1", "POL-012-C2", "POL-012-C3", "POL-011-C3"]
        return ["POL-001-C1", "POL-050-C1", "POL-011-C1"]

    final, count, topics = bounded_search(question, search, lexical.hits)
    assert topics == list(needed) and count == len(attempts) == 2
    assert attempts[1] == queries_for_topics(("cross_order", "refund_basis"))[-1]
    assert final[:3] == ["POL-001-C1", "POL-050-C1", "POL-011-C1"]
    assert len(set(final)) == len(final) == 5


def test_empty_search_terminates_without_injecting_expected_answers(lexical):
    assert bounded_search("按标价退吗？", lambda _: [], lexical.hits) == ([], 2, ["refund_basis"])
    assert bounded_search("配件丢了怎么办？", lambda _: [], lexical.hits) == ([], 1, [])


def test_non_topic_follows_normal_lexical_path(lexical):
    rows = list(lexical.run("模型权限是什么？"))
    assert [r[0] for r in rows] == ["A_bm25", "L_skill_bm25"]
    assert rows[0][1] == rows[1][1]
    assert rows[1][3:] == (1, [])


def test_retrieval_labels_and_denominators():
    assert not gold_for({"kind": "authorization", "relevant_clauses": ""}, {})
    with pytest.raises(ValueError):
        gold_for({"kind": "multi", "relevant_clauses": ""}, {})
    with pytest.raises(ValueError):
        gold_for({"kind": "answerable", "relevant_clauses": "unknown"}, {"a"})
    rows = [
        {"kind": k, "metrics": m, "latency_ms": t, "topics": topics, "searches": n}
        for k, m, t, topics, n in [
            ("authorization", None, 80, [], 1),
            ("multi", {"all_evidence_at_5": 0}, 5, ["cross_order"], 2),
            ("answerable", {"all_evidence_at_5": 1}, 10, [], 1),
        ]
    ]
    overall = summarize(rows)
    assert (overall["queries"], overall["scored"], overall["multi"]) == (3, 2, 1)
    assert overall["all_evidence_at_5"] == 0.5 and overall["multi_all_at_5"] == 0
    assert overall["retries"] == overall["routed"] == 1
    assert overall["p50_ms"] == 10


def test_incomplete_weights_and_misaligned_result_scores_fail_closed(tmp_path: Path):
    assert sort_scores(["z", "a", "k"], [.1, .1, .2]) == ["k", "a", "z"]
    with pytest.raises(ValueError):
        sort_scores(["a", "b"], [0.1])
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    path = tmp_path / config["model_revisions"]["embedding"]
    path.mkdir()
    (path / "model.safetensors").write_bytes(b"partial")
    with pytest.raises(ValueError, match="digest"):
        model_path(config, "embedding", tmp_path)


def test_dense_inputs_are_titles_and_content_never_document_identifiers(lexical):
    from scripts.evaluate_m3_retrieval import ExactDense

    dense = object.__new__(ExactDense)
    encoded = []
    dense.encode = encoded.extend
    docs = lexical.index.documents
    dense.index_documents(docs)
    assert len(encoded) == len(docs)
    assert list(dense.texts) == [d.metadata["clause_id"] for d in docs]
    assert encoded == [d.metadata["title"] + "：" + d.page_content for d in docs]
