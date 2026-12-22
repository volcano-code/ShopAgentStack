"""CPU retrieval ablation on public synthetic draft clauses. No live I/O.

Run directly from the repository root. The exact normalized dot product is
deliberate: this benchmark compares ranking quality, it never contacts Milvus.
All intermediate files are placed under the ignored .local/ directory.
"""
from __future__ import annotations

import argparse
import csv
from datetime import date, datetime, timezone
from hashlib import file_digest
from importlib.metadata import version
import json
import os
from pathlib import Path
import platform
import random
import statistics
import sys
from time import perf_counter
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services/agent"))
from shop_agent_stack.knowledge import LexicalIndex, load_drafts
from shop_agent_stack.policy_queries import queries_for_topics
from shop_agent_stack.retrieval_metrics import metrics, rrf
from shop_agent_stack.skills import activated_topics, policy_topics

CONFIG = ROOT / "evaluation/retrieval-matrix.json"
# Public LFS digests of model.safetensors for the two pinned HF commits.
WEIGHTS = {
    "7999e1d3359715c523056ef9478215996d62a620":
        "354763b9b1357bc9c44f62c6be2276321081ed2567773608c0d0785b61d5a026",
    "2cfc18c9415c912f9d8155881c133215df768a70":
        "ced967c45fd1902eb92716c9ceeca7c95a936770ea9db611f5a841b926e33fbd",
}


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def timed(fn, *args):
    started = perf_counter()
    result = fn(*args)
    return result, 1000 * (perf_counter() - started)


def model_path(config, kind, folder):
    revision = config["model_revisions"][kind]
    if folder:
        path = folder / revision
    else:
        from huggingface_hub import snapshot_download
        path = Path(snapshot_download(config[kind], revision=revision, local_files_only=True))
    if digest(path / "model.safetensors") != WEIGHTS[revision]:
        raise ValueError("Weight digest mismatch for " + kind)
    return path


class ExactDense:
    """CPU BGE encoders. Search all 240 normalized vectors, deterministic ties."""

    def __init__(self, cfg, documents, folder, threads):
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["TRANSFORMERS_OFFLINE"] = "1"
        os.environ["TOKENIZERS_PARALLELISM"] = "false"
        import numpy as np
        import torch
        from sentence_transformers import SentenceTransformer, CrossEncoder

        np.random.seed(cfg["seed"])
        torch.manual_seed(cfg["seed"])
        torch.set_num_threads(threads)
        self.cfg = cfg
        self.encoder = SentenceTransformer(str(model_path(cfg, "embedding", folder)),
                                           device="cpu", trust_remote_code=False)
        self.reranker = CrossEncoder(str(model_path(cfg, "reranker", folder)), device="cpu",
                                    trust_remote_code=False, max_length=512)
        self.index_documents(documents)
        self.search("退款规则")
        self.rerank("退款规则", list(self.texts)[:20])

    def index_documents(self, documents):
        self.texts = {d.metadata["clause_id"]: d.metadata["title"] + "：" + d.page_content
                      for d in documents}
        self.vectors = self.encode(list(self.texts.values()))

    def encode(self, texts):
        return self.encoder.encode(texts, normalize_embeddings=True, batch_size=32,
                                   show_progress_bar=False)

    def search(self, query):
        vector = self.encode([self.cfg["query_instruction"] + query])[0]
        scores = self.vectors @ vector
        return sort_scores(self.texts, scores)[:self.cfg["candidate_k"]]

    def rerank(self, query, ids):
        if not ids:
            return []
        pairs = [[query, self.texts[k]] for k in ids]
        scores = self.reranker.predict(pairs, batch_size=16, show_progress_bar=False)
        return sort_scores(ids, scores)


def sort_scores(ids, scores):
    return [k for k, _ in sorted(zip(ids, scores, strict=True), key=lambda p: (-p[1], p[0]))]


def bounded_search(question, search, hits):
    """Return five items max. No gold labels, case IDs or kind are passed in.

    Trigger on the same business topics as the host. Rank the selected evidence
    before other hits so that a retry does not displace a covered requirement.
    """
    needed = policy_topics(question)
    if not needed:
        return search(question)[:5], 1, []
    first = search(queries_for_topics(needed)[0])[:5]
    covered = activated_topics(hits[k] for k in first)
    missing = tuple(t for t in needed if t not in covered)
    second = search(queries_for_topics(missing)[-1])[:5] if missing else []
    combined = list(dict.fromkeys(first + second))
    selected = [k for k in combined if set(activated_topics([hits[k]])).intersection(needed)]
    return list(dict.fromkeys(selected + combined))[:5], 1 + int(bool(missing)), list(needed)


class Experiment:
    def __init__(self, docs, cfg, dense):
        self.index = LexicalIndex(docs, at=date(2026, 9, 15), draft_preview=True)
        self.hits = {d.metadata["clause_id"]: {"text": d.page_content,
                                              "content_hash": d.metadata["content_hash"]} for d in docs}
        self.k = cfg["candidate_k"]
        self.constant = cfg["rrf_constant"]
        self.dense = dense

    def bm25(self, query):
        return [h["clause_id"] for h in self.index.search(query, self.k)]

    def fuse(self, lexical, dense):
        return rrf([lexical, dense], self.constant)[:self.k]

    def hybrid(self, query):
        return self.dense.rerank(query, self.fuse(self.bm25(query), self.dense.search(query)))

    def run(self, query):
        """A–F reuse their shared component measurements. G measures its own path."""
        a, ta = timed(self.bm25, query)
        yield "A_bm25", a[:5], ta, 1, []
        if self.dense:
            b, tb = timed(self.dense.search, query)
            c, tc = timed(self.fuse, a, b)
            yield "B_dense", b[:5], tb, 1, []
            yield "C_rrf", c[:5], ta + tb + tc, 1, []
            for mode, ids, elapsed in (("D_bm25_rerank", a, ta), ("E_dense_rerank", b, tb),
                                       ("F_rrf_rerank", c, ta + tb + tc)):
                top, rerank_ms = timed(self.dense.rerank, query, ids)
                yield mode, top[:5], elapsed + rerank_ms, 1, []
        name = "G_skill_hybrid" if self.dense else "L_skill_bm25"
        (top, searches, topics), elapsed = timed(
            bounded_search, query, self.hybrid if self.dense else self.bm25, self.hits)
        yield name, top, elapsed, searches, topics


def gold_for(case, known):
    relevant = set(filter(None, case["relevant_clauses"].split(",")))
    if not relevant.issubset(known):
        raise ValueError("Unrecognized evidence")
    if case["kind"] in {"multi", "answerable"}:
        if not relevant:
            raise ValueError("Missing evidence")
        return relevant
    return set()


def summarize(rows):
    scored = [r for r in rows if r["metrics"] is not None]
    multi = [r for r in scored if r["kind"] == "multi"]
    ms = [r["latency_ms"] for r in rows]
    return {
        "queries": len(rows), "scored": len(scored), "multi": len(multi),
        **{k: statistics.mean(r["metrics"][k] for r in scored) for k in scored[0]["metrics"]},
        "multi_all_at_5": statistics.mean(r["metrics"]["all_evidence_at_5"] for r in multi),
        "p50_ms": statistics.median(ms),
        "p95_ms": statistics.quantiles(ms, n=100, method="inclusive")[94],
        "routed": sum(bool(r["topics"]) for r in rows),
        "retries": sum(r["searches"] - 1 for r in rows),
    }


def dump(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--models-root", type=Path, help="directory with one folder per HF revision")
    cli.add_argument("--lexical-only", action="store_true", help="separate BM25 + skill diagnostic")
    cli.add_argument("--threads", type=int, default=4, choices=range(1, 17))
    args = cli.parse_args()
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    run = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8]
    out = ROOT / ".local/m3-retrieval" / run
    out.mkdir(parents=True)
    print(out.relative_to(ROOT), flush=True)
    inputs = [CONFIG, Path(__file__).resolve(), ROOT / cfg["corpus"], ROOT / cfg["gold"]]
    inputs += [ROOT / "services/agent/shop_agent_stack" / (stem + ".py")
               for stem in ("knowledge", "skills", "policy_queries", "retrieval_metrics")]
    manifest = {"status": "RUNNING", "config": cfg, "lexical_only": args.lexical_only,
                "dense_backend": None if args.lexical_only else "exact cosine, NumPy CPU",
                "torch_threads": None if args.lexical_only else args.threads,
                "generation": "NOT_RUN", "python": platform.python_version(),
                "sha256": {str(p.relative_to(ROOT)): digest(p) for p in inputs}}
    dump(out / "manifest.json", manifest)
    try:
        docs = load_drafts(ROOT / cfg["corpus"])
        with (ROOT / cfg["gold"]).open(encoding="utf-8", newline="") as source:
            questions = list(csv.DictReader(source, delimiter="\t"))
        if len({q["id"] for q in questions}) != len(questions):
            raise ValueError("Duplicate case")
        dense = None
        if not args.lexical_only:
            manifest["packages"] = {k: version(k) for k in
                                    ("torch", "transformers", "sentence-transformers", "numpy")}
            dense = ExactDense(cfg, docs, args.models_root, args.threads)
            manifest["weights_sha256"] = WEIGHTS
        exp = Experiment(docs, cfg, dense)
        if len(exp.hits) != len(docs):
            raise ValueError("Duplicate document")
        exp.bm25("退款规则")
        rows = []
        with (out / "cases.jsonl").open("x", encoding="utf-8") as raw:
            for repeat in range(cfg["repeats"]):
                order = questions.copy()
                random.Random(cfg["seed"] + repeat).shuffle(order)
                for n, case in enumerate(order, 1):
                    gold = gold_for(case, exp.hits)
                    for mode, ids, ms, searches, topics in exp.run(case["query"]):
                        row = {"case_id": case["id"], "kind": case["kind"], "mode": mode,
                               "repeat": repeat + 1, "final": ids, "latency_ms": ms,
                               "topics": topics, "searches": searches,
                               "metrics": metrics(ids, gold) if gold else None}
                        rows.append(row)
                        raw.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
                    raw.flush()
                    if n % 12 == 0:
                        print(f"Repeat {repeat + 1}: {n}/{len(order)}", flush=True)
        if any(digest(ROOT / p) != sha for p, sha in manifest["sha256"].items()):
            raise RuntimeError("Inputs changed during evaluation")
        summary = {}
        for mode in sorted({r["mode"] for r in rows}):
            selected = [r for r in rows if r["mode"] == mode]
            summary[mode] = {"overall": summarize(selected), "repeats": [
                summarize([r for r in selected if r["repeat"] == i + 1]) for i in range(cfg["repeats"])]}
            print(mode, json.dumps(summary[mode]["overall"]))
        dump(out / "summary.json", summary)
        dump(out / "misses.json", [r for r in rows if r["metrics"] and not r["metrics"]["all_evidence_at_5"]])
        manifest["status"] = "COMPLETED"
    except BaseException as exc:
        manifest.update(status="FAILED", error_type=type(exc).__name__)
        raise
    finally:
        dump(out / "manifest.json", manifest)


if __name__ == "__main__":
    main()
