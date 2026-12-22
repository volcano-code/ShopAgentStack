"""Verify all recorded rows, then export a shareable local comparison without model weights."""
import argparse
from collections import Counter
import json
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.evaluate_m44 import (
    CONFIG, ROOT, FROZEN, digest, gold_for, choose, gate, guard,
    load_drafts, metrics, read_tsv, summarize,
)


def audit(rows, corpus, cases, repeats):
    expected = {(m, k, r) for m in 'GHIJK' for k in cases for r in range(1, repeats+1)}
    if len(rows) != len(expected) or {(r['mode'], r['id'], r['rep']) for r in rows} != expected:
        raise ValueError('missing or duplicate rows')
    for row in rows:
        case = cases[row['id']]
        gold = gold_for(case, corpus)
        trace, final = row['trace'], row['final']
        if not (1 <= len(trace) <= 2 and len(final) <= 5 and len(set(final)) == len(final)
                and math.isfinite(row['ms']) and row['ms'] >= 0 and row['kind'] == case['kind']):
            raise ValueError('invalid budget or timing')
        for step in trace:
            for name in ('lexical','dense','fused','candidates','ranked','graph'):
                ids = step[name]
                if len(ids) > 20 or len(set(ids)) != len(ids) or not set(ids) <= corpus.keys():
                    raise ValueError('invalid candidate list')
            if set(step['candidates']) != set(step['ranked']) or step['before'] != len(step['fused']):
                raise ValueError('invalid rank trace')
        if not set(final) <= {k for t in trace for k in t['ranked']}:
            raise ValueError('unretrieved evidence')
        if row['metrics'] != (metrics(final,gold) if gold else None):
            raise ValueError('score mismatch')
        if not gold and not row['guard'] == guard(case['query']) == case['kind']:
            raise ValueError('behavior mismatch')
    return {m:summarize([r for r in rows if r['mode']==m]) for m in 'GHIJK'}


def detail(rows, cases):
    result = {}
    for row in rows:
        if row['rep'] != 1 or not row['metrics']:
            continue
        case = cases[row['id']]
        gold = case['relevant_clauses'].split(',')
        summary = result.setdefault(row['id'], dict(query=case['query'], gold=gold, modes={}))
        def ranks(ids):
            return [ids.index(k)+1 if k in ids else None for k in gold]
        summary['modes'][row['mode']] = dict(final=row['final'], ranks=[
            [ranks(t[s]) for s in ('lexical','dense','fused','graph','candidates','ranked')]
            for t in row['trace']])
    return dict(sorted(result.items()))


def export(folder):
    def read(name):
        return json.loads((folder/name).read_text())
    def lines(name):
        return [json.loads(line) for line in (folder/name).read_text().splitlines()]
    manifest = read('manifest.json')
    if manifest['status'] != 'COMPLETED' or not FROZEN.items() <= manifest['inputs'].items():
        raise ValueError('incomplete study or different corpus')
    for name, value in manifest['inputs'].items():
        if not (ROOT/name).resolve().is_relative_to(ROOT) or digest(ROOT/name) != value:
            raise ValueError('input changed')
    cfg = json.loads(CONFIG.read_text())
    docs = load_drafts(ROOT/cfg['corpus'])
    corpus = {d.metadata['clause_id']:d.page_content for d in docs}
    cases = {r['id']:r for r in read_tsv(ROOT/cfg['gold'])}
    rewrites = {r['id']:{**cases[r['parent']], **r} for r in read_tsv(ROOT/'evaluation/m44-rewrites.tsv')}
    rows = lines('comparison.jsonl') + lines('graph.jsonl')
    extra = lines('rewrites.jsonl')
    scores = audit(rows, corpus, cases, 3)
    check = audit(extra, corpus, rewrites, 1)
    base = choose(scores)
    if (scores!=read('scores.json') or check!=read('rewrites.json') or manifest['base']!=base
            or manifest['graph_thresholds']!=gate(scores['K'],scores[base])):
        raise ValueError('comparison not reproducible')
    for mode in 'JK':
        traces = [s for r in rows if r['mode']==mode for s in r['trace']]
        scores[mode].update(mean_before=sum(t['before'] for t in traces)/len(traces),
                            added=sum(len(set(t['candidates'])-set(t['fused'])) for t in traces))
    return dict(scores=scores, extra=check, base=base, edges=manifest['edges'],
                build=manifest['build_ms'], gate=manifest['graph_thresholds'],
                cases={**detail(rows,cases), **detail(extra,rewrites)}, text=corpus)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    args=parser.parse_args()
    data=export(args.folder)
    template=Path(__file__).with_name('m44_view.html').read_text()
    payload=json.dumps(data,ensure_ascii=False,separators=(',',':'),allow_nan=False).replace('<',r'\u003c')
    page=args.folder/'comparison.html'
    page.write_text(template.replace('/*REPORT*/',payload))
    print(page)


if __name__=='__main__':
    main()
