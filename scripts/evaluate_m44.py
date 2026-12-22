"""Offline CPU study, fixed G/H/I/J comparison followed by paired K."""
import argparse
import csv
from datetime import date
import json
from pathlib import Path
import platform
import random
import statistics
import sys
from time import perf_counter
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.evaluate_m3_retrieval import (
    ROOT, CONFIG, WEIGHTS, ExactDense, Experiment, digest, dump, gold_for,
    load_drafts, metrics, timed, version,
)
from scripts.m44_graph import DAY, PolicyGraph, guard, retrieve

FROZEN = {
    'evaluation/m44-rewrites.tsv': '4377d19ba98b7affc3b0c4157c93d9c198050eddb1d5aa8bc6368186d73b568d',
    'evaluation/policy-scenarios-v2.tsv': '4a384df4c24723c0cfb1d1ba72aa573ef8c1740d0750cd3ba9bda453218f1860',
    'knowledge/authoring/policies.tsv': '1b754e2f57b664a315abb6146b19a8f772bc1b49b9ea588a37c53bf98df43f03',
}


def read_tsv(path):
    with path.open(encoding='utf-8', newline='') as f:
        return list(csv.DictReader(f, delimiter='\t'))


def summarize(rows):
    scored = [r for r in rows if r['metrics']]
    by_id = {}
    for row in scored:
        before = by_id.setdefault(row['id'], row)
        if row['final'] != before['final']:
            raise ValueError('ranking drift across repeats')
    latencies = [r['ms'] for r in rows]
    full = [r for r in by_id.values() if r['metrics']['all_evidence_at_5']]
    return dict(n=len(rows), scored=len(by_id), complete=len(full),
                multi=sum(r['kind']=='multi' for r in full),
                wins=sorted(r['id'] for r in full),
                **{k: statistics.mean(r['metrics'][k] for r in scored) for k in scored[0]['metrics']},
                searches=sum(len(r['trace']) for r in rows),
                second=sum(len(r['trace']) == 2 for r in rows),
                p50=statistics.median(latencies),
                p95=statistics.quantiles(latencies, n=100, method='inclusive')[94],
                graph_ms=statistics.mean(s['expansion_ms'] for r in rows for s in r['trace']),
                behavior=sum(r['guard'] == r['kind'] for r in rows if not r['metrics']))


def choose(scores):
    return max('GHI', key=lambda m: (scores[m]['multi'], scores[m]['complete'],
                                     scores[m]['recall_at_5'], -scores[m]['p95']))


def gate(k, base):
    return dict(multi=k['multi'] >= base['multi']+2, complete=k['complete'] >= base['complete'],
                recall=k['recall_at_5'] >= base['recall_at_5'], latency=k['p95'] <= 1.2*base['p95'])


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--models-root', type=Path)
    cli.add_argument('--threads', type=int, default=12, choices=range(1,17))
    args = cli.parse_args()
    cfg = json.loads(CONFIG.read_text())
    inputs = [ROOT/p for p in FROZEN] + [CONFIG, Path(__file__).resolve(),
             ROOT/'scripts/evaluate_m3_retrieval.py', ROOT/'scripts/m44_graph.py']
    inputs.extend(ROOT/'services/agent/shop_agent_stack'/(name+'.py')
                  for name in ('knowledge','policy_queries','retrieval_metrics','skills'))
    out = ROOT/'.local/m44'/uuid4().hex
    out.mkdir(parents=True)
    print(out.relative_to(ROOT), flush=True)
    info = dict(status='RUNNING', generation='NOT_RUN', threads=args.threads, python=platform.python_version(),
                weights=WEIGHTS, packages={k:version(k) for k in
                    ('torch','transformers','sentence-transformers','numpy')},
                inputs={str(p.relative_to(ROOT)): digest(p) for p in inputs})
    dump(out/'manifest.json', info)
    try:
        if not FROZEN.items() <= info['inputs'].items() or (cfg['candidate_k'],cfg['final_k'],cfg['repeats']) != (20,5,3):
            raise ValueError('unexpected inputs')
        docs = load_drafts(ROOT/cfg['corpus'])
        questions = read_tsv(ROOT/cfg['gold'])
        parents = {q['id']: q for q in questions}
        if len(questions)!=72 or len(parents)!=72 or len(docs)!=240:
            raise ValueError('unexpected size')
        graph, build_ms = timed(lambda: PolicyGraph(docs, DAY, preview=True))
        info.update(build_ms=build_ms, edges=len(graph.edges))
        exp = Experiment(docs, cfg, ExactDense(cfg, docs, args.models_root, args.threads))
        exp.bm25('退款规则')
        scores, best = {}, None

        def run(modes, cases, rounds, filename):
            runs = {m:[] for m in modes}
            with (out/filename).open('x') as raw:
                for rep in range(rounds):
                    order = cases.copy()
                    rng = random.Random(cfg['seed'] + rep)
                    rng.shuffle(order)
                    for i, case in enumerate(order, 1):
                        queue = list(modes)
                        rng.shuffle(queue)
                        for m in queue:
                            (final, trace), ms = timed(retrieve, exp, docs, graph, case['query'], m, best)
                            gold = gold_for(case, exp.hits)
                            action = guard(case['query']) if not gold else None
                            if (len(final)>5 or len(set(final))!=len(final) or len(trace)>2
                                    or any(len(t['candidates'])>20 for t in trace)
                                    or not set(final) <= exp.hits.keys() or (not gold and action!=case['kind'])):
                                raise ValueError('invalid retrieval or guard outcome')
                            row = dict(mode=m, id=case['id'], kind=case['kind'], rep=rep+1,
                                       final=final, ms=ms, trace=trace, guard=action,
                                       metrics=metrics(final,gold) if gold else None)
                            runs[m].append(row)
                            raw.write(json.dumps(row, allow_nan=False)+'\n')
                        raw.flush()
                        if i % 12 == 0:
                            print(modes,rep+1,i,round(perf_counter()-start,1),flush=True)
            return {m:summarize(rows) for m,rows in runs.items()}

        start = perf_counter()
        scores.update(run('GHIJ', questions, 3, 'comparison.jsonl'))
        best = choose(scores)
        info['base'] = best
        print('Selected', best, flush=True)
        dump(out/'baseline.json',scores)
        scores.update(run('K', questions, 3, 'graph.jsonl'))
        dump(out/'scores.json',scores)
        info['graph_thresholds'] = gate(scores['K'],scores[best])
        rewrites = [{**parents[r['parent']], **r} for r in read_tsv(ROOT/'evaluation/m44-rewrites.tsv')]
        dump(out/'rewrites.json', run('GHIJK', rewrites, 1, 'rewrites.jsonl'))
        if any(digest(ROOT/k)!=v for k,v in info['inputs'].items()):
            raise RuntimeError('inputs changed')
        info['status']='COMPLETED'
        for m,s in scores.items():
            print(m,s['complete'],s['multi'],round(s['recall_at_5'],5),round(s['p95'],2))
    except BaseException as exc:
        info.update(status='FAILED', error=type(exc).__name__)
        raise
    finally:
        dump(out/'manifest.json',info)


if __name__ == '__main__':
    main()
