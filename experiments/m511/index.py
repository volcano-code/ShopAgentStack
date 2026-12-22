"""Private CPU retrieval service for public, synthetic catalogue text only."""

import argparse
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import signal
import socketserver
import sqlite3
from collections import Counter
from shop_agent_stack.knowledge import tokens
from shop_agent_stack.product_recall import REVIEWED_FILE, read_generation
from shop_agent_stack.product_language import joint_evidence
from shop_agent_stack.retrieval_metrics import rrf

ROOT = Path(__file__).resolve().parents[2]


def documents():
    with (ROOT / "catalog/products.tsv").open(encoding="utf8") as f:
        rows = list(csv.DictReader(f, delimiter="|"))
    docs = {
        r["name"]: " ".join(
            r[k]
            for k in ("name", "category", "description", "material", "specification")
        )
        for r in rows
    }
    if not docs or len(docs) != len(rows) or not all(docs):
        raise ValueError("catalogue must have unique names")
    return docs


def sync(db, docs, revision, encode):
    """Single writer. Publish only after all inserted/changed vectors are valid."""
    db.execute(
        "CREATE TABLE IF NOT EXISTS vectors(name TEXT PRIMARY KEY, digest TEXT, vec TEXT)"
    )
    hashes = {
        k: hashlib.sha256((revision + "\0" + v).encode()).hexdigest()
        for k, v in docs.items()
    }
    cache = {
        k: (d, json.loads(v))
        for k, d, v in db.execute("SELECT name,digest,vec FROM vectors")
    }
    changed = [k for k in docs if k not in cache or hashes[k] != cache[k][0]]
    fresh = encode([docs[k] for k in changed]) if changed else []
    vectors = {k: cache[k][1] for k in docs if k not in changed}
    vectors.update(
        {k: list(map(float, v)) for k, v in zip(changed, fresh, strict=True)}
    )
    if len({len(v) for v in vectors.values()}) != 1 or not all(
        math.isclose(math.hypot(*v), 1, abs_tol=1e-4) for v in vectors.values()
    ):
        raise ValueError("invalid normalized embeddings")
    with db:
        db.executemany(
            "DELETE FROM vectors WHERE name=?",
            [(k,) for k in cache.keys() - docs.keys()],
        )
        db.executemany(
            "INSERT OR REPLACE INTO vectors VALUES(?,?,?)",
            [(k, hashes[k], json.dumps(vectors[k])) for k in changed],
        )
    return {k: vectors[k] for k in docs}, len(changed)


def reviewed(path, revision):
    rows, version = read_generation(path)
    docs, vectors = {}, {}
    for name, body, digest, vec in rows:
        if hashlib.sha256((revision + "\0" + body).encode()).hexdigest() != digest:
            raise ValueError("product index revision mismatch")
        docs[name], vectors[name] = body, json.loads(vec)
    return docs, vectors, version


def lexical(query, docs):
    rows = {k: Counter(tokens(text)) for k, text in docs.items()}
    df = Counter(t for r in rows.values() for t in r)
    n = len(rows)
    avg = sum(sum(r.values()) for r in rows.values()) / n
    scores = {}
    for k, r in rows.items():
        norm = 1.5 * (0.25 + 0.75 * sum(r.values()) / avg)
        scores[k] = sum(
            math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5)) * r[t] * 2.5 / (r[t] + norm)
            for t in set(tokens(query))
            if t in r
        )
    return [k for k in sorted(scores, key=lambda k: (-scores[k], k)) if scores[k] > 0][
        :20
    ]


def search(query, docs, vectors, qvec, rerank):
    bm = lexical(query, docs)
    cosine = {
        k: sum(a * b for a, b in zip(v, qvec, strict=True)) for k, v in vectors.items()
    }
    dense = sorted(cosine, key=lambda k: (-cosine[k], k))[:20]
    fused = rrf([dense, bm])[:12]
    pool = list(dict.fromkeys(fused + dense[:2]))
    values = rerank(query, [docs[k] for k in pool])
    scores = dict(zip(pool, map(float, values), strict=True))
    ordered = sorted(pool, key=lambda k: -scores[k])
    # Keep the three best cross-encoder hits and protect dense recall at k=5.
    keep = set(list(dict.fromkeys(ordered[:3] + dense[:2] + ordered))[:5])
    ranked = [name for name in ordered if name in keep]
    return dict(
        joint=joint_evidence(query, docs, ranked),
        lexical=bm[:5],
        dense=dense[:5],
        fused=fused[:5],
        ranked=ranked,
        cosine=[round(float(cosine[k]), 6) for k in dense[:5]],
        scores=[round(scores[k], 6) for k in ranked],
    )


class Engine:
    def __init__(self, models, db, reviewed_path=None):
        from scripts.evaluate_m3_retrieval import model_path, CONFIG
        from sentence_transformers import SentenceTransformer, CrossEncoder
        import torch

        torch.set_num_threads(2)
        cfg = json.loads(CONFIG.read_text())
        self.encoder = SentenceTransformer(
            str(model_path(cfg, "embedding", models)),
            device="cpu",
            trust_remote_code=False,
        )
        self.ranker = CrossEncoder(
            str(model_path(cfg, "reranker", models)),
            device="cpu",
            trust_remote_code=False,
            max_length=160,
        )
        self.prefix = cfg["query_instruction"]
        self.reviewed_path = reviewed_path
        self.revision = cfg["model_revisions"]["embedding"]
        self.docs = documents()
        self.vectors, changed = sync(db, self.docs, self.revision, self.encode)
        self.version = hashlib.sha256(
            json.dumps(self.docs, sort_keys=True).encode()
        ).hexdigest()
        print(
            json.dumps(
                dict(count=len(self.docs), changed=changed, version=self.version)
            ),
            flush=True,
        )

    def encode(self, texts):
        return self.encoder.encode(
            texts, normalize_embeddings=True, show_progress_bar=False
        )

    def lookup(self, q):
        docs, vectors, version = self.docs, self.vectors, self.version
        if self.reviewed_path is not None and self.reviewed_path.exists():
            docs, vectors, version = reviewed(self.reviewed_path, self.revision)
            if not docs:
                raise ValueError("empty product index")
        vector = self.encode([self.prefix + q])[0].tolist()

        def score(query, docs):
            return self.ranker.predict(
                [[query, d] for d in docs], batch_size=12, show_progress_bar=False
            )

        return dict(search(q, docs, vectors, vector, score), version=version)


class Request(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(5)
        try:
            q = json.loads(self.rfile.readline(1024))
            if not isinstance(q, str) or not 1 <= len(q) <= 160:
                raise ValueError()
            response = self.server.engine.lookup(q)
            self.wfile.write(json.dumps(response, allow_nan=False).encode() + b"\n")
        except Exception:
            return


def main():
    from tools.shop_demo.state import load

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--models", type=Path, required=True)
    p.add_argument("--state", type=Path, required=True)
    args = p.parse_args()
    state = args.state.resolve()
    owner, _ = load(ROOT, state)
    if not owner["options"].get("product_recall") or state.stat().st_mode & 0o077:
        p.error("private product recall demo required")
    with sqlite3.connect(state / "products.sqlite") as db:
        engine = Engine(args.models.resolve(), db, state / "inference" / REVIEWED_FILE)
    os.chdir(state / "inference")
    sock = Path("products.sock")
    with socketserver.UnixStreamServer(str(sock), Request) as server:
        node = sock.stat().st_ino
        server.engine = engine
        sock.chmod(0o666)
        signal.signal(signal.SIGTERM, lambda *_: exit_service())
        try:
            server.serve_forever()
        finally:
            if sock.is_socket() and sock.stat().st_ino == node:
                sock.unlink()


def exit_service():
    raise SystemExit(0)


if __name__ == "__main__":
    main()
