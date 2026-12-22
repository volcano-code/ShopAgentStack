import csv
from datetime import date
import json
import pytest
from scripts.evaluate_m3_retrieval import ROOT, CONFIG, Experiment, load_drafts, bounded_search
from scripts.m44_graph import PolicyGraph, facets, retain, guard, retrieve

CFG = json.loads(CONFIG.read_text())
DAY = date(2026, 9, 15)


@pytest.fixture
def docs():
    return load_drafts(ROOT / CFG['corpus'])


def test_topic_diversity():
    candidates = ['a','b','c','d','e','f']
    hits = {k: {'text': '缺少配件，确认发生阶段'} for k in candidates}
    hits['f'] = {'text':'未接入短信通知服务'}
    topics = facets('配件缺失，能发短信吗')
    assert len(topics) >= 2
    assert 'f' in retain(candidates, topics, hits)


def test_graph_sources_and_bound(docs):
    graph = PolicyGraph(docs, DAY, preview=True)
    keys = {d.metadata['clause_id'] for d in docs}
    assert graph.edges and all(e.clause in keys and e.version == 1 and len(e.digest)==64 for e in graph.edges)
    assert {'商品类别','申请条件','订单状态','所需证明','例外','政策版本'} <= {e.relation for e in graph.edges}
    found = graph.expand('配件缺失，短信通知和物流轨迹', docs, DAY)
    assert found and len(found) <= 20 and len(set(found)) == len(found)
    assert PolicyGraph(docs, DAY).expand('短信通知', docs, DAY) == []


@pytest.mark.parametrize('change', [
    {'visibility':'STAFF'}, {'status':'WITHDRAWN'}, {'version':2},
    {'effective_to':'2026-09-15'}, {'effective_from':'2026-10-01'},
    {'content_hash':'x'}, {'status':'DRAFT'}])
def test_stale_or_hidden_disables_graph(docs, change):
    for d in docs:
        d.metadata.update(status='PUBLISHED', effective_from='2026-01-01')
    graph = PolicyGraph(docs, DAY)
    assert graph.expand('短信通知', docs, DAY)
    docs[0].metadata.update(change)
    assert graph.expand('短信通知', docs, DAY) is None


def test_no_label_routing_or_third_search(docs):
    class Stub:
        def search(self, q):
            return list(exp.hits)[:20]
        def rerank(self, q, ids):
            assert len(ids) <= 20
            return ids
    exp = Experiment(docs, CFG, Stub())
    graph = PolicyGraph(docs, DAY, preview=True)
    for prompt in ('两笔订单各退一件，按标价退吗', '保修和短信通知，能补发吗'):
        for mode in 'GHIJK':
            result, trace = retrieve(exp, docs, graph, prompt, mode, 'I')
            assert len(result) <= 5 and len(set(result)) == len(result)
            assert 1 <= len(trace) <= 2
            if mode == 'G':
                assert result == bounded_search(prompt, exp.hybrid, exp.hits)[0]


def test_behavior_cases():
    with (ROOT / CFG['gold']).open() as f:
        rows=[r for r in csv.DictReader(f, delimiter='\t') if not r['relevant_clauses']]
    assert len(rows)==12
    for r in rows:
        assert guard(r['query']) == r['kind']


def test_snapshot_withdrawal_falls_back_to_new_candidates(docs):
    from scripts.m44_snapshot import PublishedGraph
    for d in docs:
        d.metadata.update(status='PUBLISHED', effective_from='2026-01-01')
    index = PublishedGraph(docs, DAY, epoch=7)
    removed = docs[0].metadata['clause_id']
    docs[0].metadata['status'] = 'WITHDRAWN'
    docs[1].metadata['visibility'] = 'STAFF'
    def local(q, active, neighbors):
        assert neighbors is None
        assert all(x.metadata['visibility']=='CUSTOMER' for x in active)
        assert removed not in {x.metadata['clause_id'] for x in active}
        return [removed] + [active[0].metadata['clause_id']]
    assert index.rank('退货', DAY, lambda: (8, docs), local) == [docs[2].metadata['clause_id']]


def test_no_publication_on_concurrent_change(docs):
    from scripts.m44_snapshot import PublishedGraph
    for d in docs:
        d.metadata.update(status='PUBLISHED', effective_from='2026-01-01')
    index = PublishedGraph(docs, DAY, epoch=7)
    def withdraw(q, active, neighbors):
        assert neighbors
        docs[0].metadata['status'] = 'WITHDRAWN'
        return neighbors
    assert index.rank('耳机拆封', DAY, lambda: (7, docs), withdraw) == []


@pytest.mark.parametrize('status', ['WITHDRAWN', 'DRAFT', 'REVIEW'])
def test_drafts_never_enter_published_graph(docs, status):
    from scripts.m44_snapshot import PublishedGraph
    docs[0].metadata.update(status=status, effective_from='2026-01-01')
    index = PublishedGraph(docs, DAY, epoch=1)
    assert not index.graph.edges
    assert index.rank('退款', DAY, lambda: (1, docs), lambda *_: pytest.fail('empty source')) == []


def test_report_thresholds_and_tie_break():
    from scripts.evaluate_m44 import gate, choose
    row=dict(multi=6,complete=48,recall_at_5=.85,p95=100)
    assert choose({'G':row,'H':dict(row,p95=90),'I':dict(row,complete=47)}) == 'H'
    assert all(gate(dict(row,multi=8,p95=120),row).values())
    assert not any(gate(dict(row,multi=7,p95=121,complete=47,recall_at_5=.84),row).values())


def test_audit_rejects_missing_or_duplicate_runs():
    from scripts.report_m44 import audit
    with pytest.raises(ValueError):
        audit([], {}, {'E001':{}}, 3)
    with pytest.raises(ValueError):
        audit([{'id':'A', 'mode':'G', 'rep':1}] * 5, {}, {'A':{}}, 1)


def test_query_paths_do_not_contain_case_or_clause_ids():
    import re
    for name in ('m44_graph.py', 'm44_snapshot.py'):
        assert not re.search(r'POL-\d{3}|[ER]\d{3}\b|relevant_clauses', (ROOT/'scripts'/name).read_text())
