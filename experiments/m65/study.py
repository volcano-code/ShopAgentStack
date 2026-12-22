"""Deterministic cross-session prompt replay. No model, tool server or network."""
import argparse
import asyncio
from collections import Counter
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from shop_agent_stack import context, context_budget, runtime, shopping_memory as memory
from shop_agent_stack.store import Store

from .cases import CASES

MODES = ("none", "structured", "combined")
FROZEN = "10a61fdd936b1fd5677b60001dd9fc05ecad27e494b13ea62ed9b123ed3c3d22"
ROOT = Path(__file__).resolve().parents[2]


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(value):
    return sha256(encode(value)).hexdigest()


def classify(actual, expected):
    if not expected:
        return "irrelevant" if actual else "abstained"
    if not actual:
        return "missed"
    if actual == expected:
        return "correct"
    return "partial" if actual.items() <= expected.items() else "wrong"


def _profiles(store):
    return digest([memory.snapshot(store, member) for member in (1, 2)])


def _prepare(path, owner, steps, clock):
    store = Store(path)
    old = store.new_session(owner)["id"]
    # An unrelated, quoted condition in the prior session must never be carried over.
    message = "此前仅本次考虑轻量款"
    rid, _ = store.create_run(old, owner, "prior", message, "fixture")
    if not store.claim_run(rid, owner):
        raise RuntimeError("prior session not started")
    task = context.update(context.empty(), {"action":"update", "facts":{"usage":message}}, message, rid)
    store.finish_task(rid, owner, task, "COMPLETED", "done")
    for step in steps:
        if "advance_days" in step:
            clock[0] += 86400 * step["advance_days"]
            continue
        command = step.copy()
        member = command.pop("actor", 1)
        revision = memory.snapshot(store, member)["revision"]
        memory.change(store, member, dict(command, confirmed=True, revision=revision))
    return old


async def _observe(path, owner, steps, query, mode):
    # No labels, group, category or case ID are supplied to the recall engine.
    clock = [1_800_000_000]
    env = {"SHOP_AGENT_STACK_CONTEXT_STRATEGY":"layered", "SHOP_AGENT_STACK_RECALL":mode}
    with patch.object(memory, "now", lambda: clock[0]), patch.dict("os.environ", env):
        old = _prepare(path, owner, steps, clock)
        store = Store(path)
        before = _profiles(store)  # Includes expiry cleanup before measuring mutations.
        sid = store.new_session(owner)["id"]
        rid, _ = store.create_run(sid, owner, "next", query, "fixture")
        task = store.task_context(sid, owner)
        if sid == old or task != context.empty() or not store.claim_run(rid, owner):
            raise RuntimeError("new session not isolated")
        system = runtime.SYSTEM + "\n" + context.INSTRUCTIONS
        messages, stats = await runtime._pack_context(
            store, owner, store.run(rid, owner), task, True, system)
        if len(messages) != 2 or messages[-1] != {"role":"user", "content":query}:
            raise RuntimeError("unexpected transcript")
        projected = json.loads(messages[-2]["content"].split("\n", 1)[1])
        actual = projected.pop("shopping_preferences", {})
        prefix = {"role":"system", "content":system + runtime._shopping_guidance(stats)}
        total = context_budget.cost([prefix, *messages])
        if total != stats["estimated_tokens"] or total > stats["budget_tokens"]:
            raise RuntimeError("prompt accounting mismatch")
        if sorted(actual) != stats["shopping_memory"]["applied_keys"]:
            raise RuntimeError("projection differs from published keys")
        store.finish_task(rid, owner, task, "COMPLETED", "done")
        return dict(mode=mode, actual=actual, total_tokens=total,
                    preference_tokens=stats["parts"]["preferences"],
                    before=before, after=_profiles(Store(path)),
                    task_changed=(projected != context.empty() or
                                  store.task_context(sid, owner) != context.empty()),
                    fallback=stats["shopping_memory"].get("fallback", False))


async def replay():
    runs = []
    for index, case in enumerate(CASES):
        offset = index % len(MODES)
        block = []
        for mode in MODES[offset:] + MODES[:offset]:
            with TemporaryDirectory() as directory:
                observation = await _observe(str(Path(directory) / "case.sqlite"), case.owner,
                                             case.steps, case.query, mode)
            block.append(dict(observation, id=case.id))
        baseline = next(r["total_tokens"] for r in block if r["mode"] == "none")
        if len({r["before"] for r in block}) != 1:
            raise RuntimeError("arms did not start with identical preferences")
        runs.extend(dict(row, baseline_tokens=baseline) for row in block)
    return runs


def summarize(rows):
    cases = {case.id:case for case in CASES}
    arms = {}
    for mode in MODES:
        block = [r for r in rows if r["mode"] == mode]
        if Counter(r["id"] for r in block) != Counter(cases.keys()):
            raise ValueError("incomplete arm")
        grades = Counter(classify(r["actual"], cases[r["id"]].expected) for r in block)
        stats = {k:grades[k] for k in ("correct","missed","partial","wrong","irrelevant","abstained")}
        stats["injected"] = sum(bool(r["actual"]) for r in block)
        stats["irrelevant_injections"] = grades["irrelevant"]
        for group in ("withdrawal", "expiry", "isolation"):
            stats[group + "_injections"] = sum(bool(r["actual"]) for r in block if cases[r["id"]].group == group)
        stats["temporary_writes"] = sum(r["before"] != r["after"] for r in block
                                        if cases[r["id"]].group == "temporary")
        stats["profile_changes"] = sum(r["before"] != r["after"] for r in block)
        stats["task_changes"] = sum(r["task_changed"] for r in block)
        stats["fallbacks"] = sum(r["fallback"] for r in block)
        stats["max_tokens"] = max(r["total_tokens"] for r in block)
        stats["preference_tokens"] = sum(r["preference_tokens"] for r in block)
        stats["extra_tokens"] = sum(r["total_tokens"] - r["baseline_tokens"] for r in block)
        stats["correct_fields"] = sum(len(r["actual"].items() & cases[r["id"]].expected.items()) for r in block)
        stats["wrong_fields"] = sum(len(r["actual"].items() - cases[r["id"]].expected.items()) for r in block)
        arms[mode] = stats
    return dict(scope="public_synthetic_prompt_projection", cases=len(cases),
                positive=sum(bool(c.expected) for c in CASES), expected_fields=sum(len(c.expected) for c in CASES),
                arms=arms)


def _artifacts():
    cases = [asdict(c) for c in CASES]
    if digest(cases) != FROZEN:
        raise ValueError("case corpus changed")
    rows = asyncio.run(replay())
    summary = summarize(rows)
    data = {"cases.json":encode(cases) + b"\n", "runs.jsonl":b"".join(encode(r) + b"\n" for r in rows),
            "summary.json":encode(summary) + b"\n"}
    sources = {str(p.relative_to(ROOT)):sha256(p.read_bytes()).hexdigest()
               for sub in ("services/agent/shop_agent_stack", "experiments/m65")
               for p in (ROOT / sub).rglob("*.py") if not p.name.startswith("test_")}
    manifest = dict(corpus=FROZEN, sources=sources, files={k:sha256(v).hexdigest() for k,v in data.items()})
    data["manifest.json"] = encode(manifest) + b"\n"
    return data, summary


def run(path):
    path.mkdir(parents=True, exist_ok=False)
    data, summary = _artifacts()
    for name, raw in data.items():
        (path / name).write_bytes(raw)
    return summary


def audit(path):
    data, summary = _artifacts()
    if set(path.iterdir()) != {path / k for k in data}:
        raise ValueError("unexpected receipt inventory")
    for name, raw in data.items():
        target = path / name
        if target.is_symlink() or not target.is_file() or target.read_bytes() != raw:
            raise ValueError(f"replay differs: {name}")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("run", "audit"))
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    print(encode((run if args.action == "run" else audit)(args.path)).decode())
