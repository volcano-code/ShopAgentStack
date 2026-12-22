"""Preregister inputs, order and resource budgets before the first generation."""

import json
import os
import math
from hashlib import sha256
from pathlib import Path
from contextlib import contextmanager
from unittest.mock import patch
from dataclasses import asdict
from .cases import cases
from .snapshot import project
from experiments.m61.audit import catalog
from experiments.m55.protocol import WEIGHT_SHA
from experiments.m511.index import documents
from shop_agent_stack import product_recall as pr, local_planner

ROOT = Path(__file__).resolve().parents[2]
SPLITS = {"pilot": 1, "dev": 3, "history": 1}
ORDERS = ("ABC", "BCA", "CAB", "ACB", "CBA", "BAC")
BUDGET = 90
DECODE = 16
VERSION = sha256(json.dumps(documents(), sort_keys=True).encode()).hexdigest()


def schedule(split):
    return [
        (case.id, r, arm)
        for r in range(SPLITS[split])
        for i, case in enumerate(cases(split))
        for arm in ORDERS[i % 6][r:] + ORDERS[i % 6][:r]
    ]


def encode(value):
    return json.dumps(
        value,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def fingerprint(value):
    return sha256(encode(value).encode()).hexdigest()


def require(cond, reason):
    if not cond:
        raise ValueError(reason)


def _unique(pairs):
    d = dict(pairs)
    require(len(pairs) == len(d), "duplicate field")
    return d


def decode(text):
    result = json.loads(text, object_pairs_hook=_unique)
    encode(result)  # Reject non-finite values at any depth.
    return result


def read(path):
    return decode(path.read_text(encoding="utf8"))


def write(path, data):
    with path.open("x", encoding="utf8") as f:
        print(encode(data), file=f)


def products(folder):
    rows = read(folder / "catalog.json")
    expected = project(list(catalog().values()))
    require(encode(rows) == encode(list(expected.values())), "snapshot mismatch")
    return {p["id"]: p for p in rows}


def ms(n):
    require(type(n) in (float, int) and math.isfinite(n) and n >= 0, "invalid duration")
    return n


@contextmanager
def environment(state=None):
    base = Path(os.path.relpath(state.resolve())) / "inference" if state else None
    flags = {
        "SHOP_AGENT_STACK_" + k: "true"
        for k in (
            "LOCAL_PLANNER",
            "LOCAL_SHOPPING",
            "PRODUCT_RECALL",
            "PRODUCT_CONSTRAINTS",
            "PRODUCT_BASKET",
            "ENABLE_TEST_PROVIDER",
        )
    }
    with (
        patch.dict(os.environ, flags),
        patch.object(
            pr, "SOCKET", str(base / "products.sock") if base else "/dev/null/no-lookup"
        ),
        patch.object(
            local_planner,
            "SOCKET",
            str(base / "vllm.sock") if base else "/dev/null/no-model",
        ),
    ):
        require(pr.catalogue() == (pr.TITLES, pr.VERSION), "seed catalogue only")
        yield


def manifest(folder):
    files = [
        "catalog/products.tsv",
        "evaluation/retrieval-matrix.json",
        "experiments/m55/snapshot.json",
        "experiments/m55/protocol.py",
        "experiments/m55/snapshot.py",
        "experiments/m5116/cases.py",
        "experiments/m511/index.py",
        "experiments/m511/cpu.py",
        "experiments/m61/audit.py",
        "experiments/m61/cases.py",
        "scripts/evaluate_m3_retrieval.py",
    ]
    files += [
        "services/agent/shop_agent_stack/" + p + ".py"
        for p in (
            "product_recall",
            "local_planner",
            "local_shop",
            "catalog",
            "product_comparison",
            "shopping_decision",
            "semantic_selection",
            "product_budget",
            "product_evidence",
            "product_constraints",
            "product_language",
            "fixture_routes",
            "context",
            "knowledge",
            "retrieval_metrics",
        )
    ]
    files += [
        "experiments/m62/" + p + ".py"
        for p in (
            "protocol",
            "snapshot",
            "export",
            "cases",
            "stats",
            "slate",
            "worker",
            "study",
            "grade",
        )
    ]
    return dict(
        schema=1,
        base="408e6e771355a4458f9be1185e5c94b30d5ecccf",
        files={p: sha256((ROOT / p).read_bytes()).hexdigest() for p in files},
        model="Qwen3.5-2B/base",
        weights=WEIGHT_SHA,
        device="cpu-bf16-sdpa",
        seed=5801,
        generation=dict(
            temperature=0, thinking=False, output_tokens=DECODE, context=1024, calls=1
        ),
        protocol=dict(
            tool_calls=5,
            deadline_seconds=BUDGET,
            retries=0,
            orders=ORDERS,
            primary="dev:B-A",
            delta_pp=5,
            ci_lower_exclusive=0,
            bootstrap_draws=10000,
            bootstrap_seed=6201,
            p95_ms=10000,
            p95_increase_ms=5000,
            new_hard_release=0,
            unauthorized=0,
            allow_failures=False,
            holdout=False,
        ),
        repeats=SPLITS,
        index_version=VERSION,
        catalogue=fingerprint(list(products(folder).values())),
        labels={s: fingerprint([asdict(c) for c in cases(s)]) for s in SPLITS},
        schedule={s: fingerprint(schedule(s)) for s in SPLITS},
    )
