"""Isolated BGE add/edit/remove probe. Never edit the demo database or seed."""

import argparse
import json
from pathlib import Path
import sqlite3
from .index import sync, documents


def probe(db, docs, revision, encode):
    first, last = list(docs)[0], list(docs)[-1]
    edited = {**docs, first: docs[first] + "（合成修订）"}
    removed = {k: v for k, v in edited.items() if k != last}
    counts = []
    sizes = []
    for current in (docs, docs, edited, removed, edited):
        vectors, n = sync(db, current, revision, encode)
        names = {r[0] for r in db.execute("SELECT name FROM vectors")}
        if set(current) != set(vectors) or names != set(current):
            raise ValueError("incorrect index membership")
        sizes.append(len(vectors))
        counts.append(n)
    if counts != [len(docs), 0, 1, 0, 1]:
        raise ValueError("unexpected incremental encoding")
    return dict(sizes=sizes, encoded=counts)


if __name__ == "__main__":
    from scripts.evaluate_m3_retrieval import CONFIG, model_path
    from sentence_transformers import SentenceTransformer
    import torch

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--models", type=Path, required=True)
    args = p.parse_args()
    torch.set_num_threads(2)
    cfg = json.loads(CONFIG.read_text())
    encoder = SentenceTransformer(
        str(model_path(cfg, "embedding", args.models)),
        device="cpu",
        trust_remote_code=False,
        local_files_only=True,
    )

    def encode(texts):
        return encoder.encode(texts, normalize_embeddings=True, show_progress_bar=False)

    with sqlite3.connect(":memory:") as db:
        print(
            json.dumps(
                probe(db, documents(), cfg["model_revisions"]["embedding"], encode)
            )
        )
