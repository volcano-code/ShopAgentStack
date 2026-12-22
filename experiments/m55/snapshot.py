"""Require the exact public, locally cached checkpoint used for this experiment."""

import hashlib
from pathlib import Path
import json
from .protocol import WEIGHT_SHA


def file_digest(path):
    sha = hashlib.sha256()
    with path.open("rb") as f:
        for part in iter(lambda: f.read(8 << 20), b""):
            sha.update(part)
    return sha.hexdigest()


def verify_files(root, expected):
    for name, digest in expected.items():
        if not (root / name).is_file() or file_digest(root / name) != digest:
            raise ValueError(f"checkpoint mismatch: {name}")


def verify_model(root):
    files = json.loads(Path(__file__).with_name("snapshot.json").read_text())
    if (
        list(root.glob("*.safetensors")) != [root / "model.safetensors-00001-of-00001.safetensors"]
        or files["model.safetensors-00001-of-00001.safetensors"] != WEIGHT_SHA
    ):
        raise ValueError("wrong model snapshot")
    verify_files(root, files)
