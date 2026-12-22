"""A separate lock. Never rewrite the published M6.2 archive to accept a new tree."""

from hashlib import sha256
from pathlib import Path

from experiments.m62 import protocol as base
from shop_agent_stack.product_ranking import STAGES


def freeze_trial(config: dict) -> dict:
    base.require(set(config) == {"folder"}, "unregistered experiment parameters")
    lock = base.manifest(Path(config["folder"]))
    files = [
        f"experiments/m62r/{name}.py"
        for name in (
            "protocol",
            "study",
            "grade",
            "contracts",
            "retrieval",
            "selector",
            "order_probe",
        )
    ]
    files += [
        "services/agent/shop_agent_stack/" + name + ".py"
        for name in ("product_choices", "product_ranking")
    ]
    lock["files"].update(
        {p: sha256((base.ROOT / p).read_bytes()).hexdigest() for p in files}
    )
    lock.update(
        schema="m62r-2",
        base="527fb98ebd4f6fc9dcb4ebd7a63b2ecf996eb103",
        retrieval=STAGES,
        duplicate_control="old first per slot vs first distinct combination",
        strategies=dict(
            A="first distinct",
            B="ambiguous, >1 distinct, hints for every pending choice",
            C="all eligible (exploratory)",
        ),
        prompt="neutral single basket letter or ?",
        primary_population="public dev only",
    )
    return lock


def verify(folder):
    lock = freeze_trial(dict(folder=folder))
    base.require(
        base.encode(lock) == base.encode(base.read(folder / "manifest.json")),
        "code, settings or snapshot changed",
    )
    return lock
