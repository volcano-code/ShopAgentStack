"""Publish a complete, reviewed export for the private synthetic product demo."""

from contextlib import closing
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile

from experiments.m511.index import ROOT, reviewed, sync
from shop_agent_stack.product_recall import (
    REVIEWED_FILE,
    generation_rows,
    read_generation,
)


def resources():
    from scripts.evaluate_m3_retrieval import CONFIG, model_path
    from tools.shop_demo.state import load

    state = Path(os.environ["SHOP_AGENT_STACK_M61_STATE"]).resolve()
    models = Path(os.environ["SHOP_AGENT_STACK_M61_MODELS"]).resolve()
    owner, _ = load(ROOT, state)
    if not owner["options"].get("product_recall"):
        raise ValueError("private product recall demo required")
    cfg = json.loads(CONFIG.read_text())

    def encode(texts):
        from sentence_transformers import SentenceTransformer
        import torch

        torch.set_num_threads(2)
        encoder = SentenceTransformer(
            str(model_path(cfg, "embedding", models)),
            device="cpu",
            local_files_only=True,
            trust_remote_code=False,
        )
        return encoder.encode(texts, normalize_embeddings=True, show_progress_bar=False)

    return (
        state / "inference" / REVIEWED_FILE,
        cfg["model_revisions"]["embedding"],
        encode,
    )


def documents(snapshot, approved_titles):
    fields = ("name", "category", "description", "material", "specification")
    if (
        not isinstance(snapshot, dict)
        or not isinstance(snapshot.get("products"), list)
        or not isinstance(approved_titles, frozenset)
    ):
        raise ValueError("invalid catalogue export")
    docs = {}
    for row in snapshot["products"]:
        if not isinstance(row, dict):
            raise ValueError("invalid catalogue row")
        published, deleted = row.get("publish_status"), row.get("delete_status", 0)
        if any(
            type(flag) is not int or flag not in (0, 1) for flag in (published, deleted)
        ):
            raise ValueError("invalid visibility status")
        if not published or deleted:
            continue
        values = [row.get(k) for k in fields]
        if any(
            not isinstance(v, str) or not v.strip() or not v.isprintable()
            for v in values
        ):
            raise ValueError("invalid public text")
        name = values[0]
        if name not in approved_titles:
            raise ValueError("unapproved product title")
        if (
            name in docs
            or not re.fullmatch(r"[\w-]{2,32} [\w -]{2,64}", name)
            or name != " ".join(name.split())
        ):
            raise ValueError("invalid or duplicate title")
        docs[name] = " ".join(values)
    return docs


def refresh_catalog(
    snapshot: dict, approved_titles: frozenset[str], previous_version: str
) -> str:
    """CAS against the active generation. Use an empty version only for first publication."""
    docs = documents(snapshot, approved_titles)
    path, revision, encode = resources()
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        current = read_generation(path)[1] if path.exists() else ""
        if current != previous_version:
            raise ValueError("stale catalogue version")
        with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
            stage = Path(tmp) / path.name
            if current:
                shutil.copyfile(path, stage)
            with closing(sqlite3.connect(stage)) as db, db:
                if docs:
                    sync(db, docs, revision, encode)
                else:
                    db.execute("DROP TABLE IF EXISTS vectors")
                    db.execute(
                        "CREATE TABLE vectors(name TEXT PRIMARY KEY, digest TEXT, vec TEXT)"
                    )
                db.execute("DROP TABLE IF EXISTS docs")
                db.execute("CREATE TABLE docs(name TEXT PRIMARY KEY, body TEXT)")
                db.executemany("INSERT INTO docs VALUES(?,?)", docs.items())
                _, version = generation_rows(db)
                db.execute("DROP TABLE IF EXISTS generation")
                db.execute("CREATE TABLE generation(version TEXT)")
                db.execute("INSERT INTO generation VALUES(?)", (version,))
            # Reopen through the exact reader used for live lookups before switching.
            stored, _, digest = reviewed(stage, revision)
            if stored != docs or digest != version:
                raise ValueError("incomplete product index")
            stage.chmod(0o644)
            os.replace(stage, path)
            return version
