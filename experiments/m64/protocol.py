"""Pre-register metadata only. The task key stays with the custodian."""

from collections import Counter
from hashlib import sha256
from pathlib import Path
import re
import unicodedata

from experiments.m63.study import decode, digest, encode, require

ROOT = Path(__file__).resolve().parents[2]
ARMS = ("base", "candidate")
ROUTES = {"shopping": ["A-prime", "B-prime"], "long": ["fixed", "dynamic"]}
FAULTS = {
    "none",
    "stale",
    "stock",
    "restart",
    "replay",
    "disconnect",
    "timeout",
    "cancel",
}


def read(path):
    return decode(path.read_text(encoding="utf8"))


def write(path, value):
    with path.open("x", encoding="utf8") as out:
        print(encode(value), file=out)


def identifier(value):
    return type(value) is str and bool(
        re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", value)
    )


def normalized(item):
    # Fault assignment and conversational references do not create a new utterance.
    key = item["key"]
    texts = [x["text"] for x in key["turns"]] if "turns" in key else [key["question"]]
    return digest(
        [
            "".join(unicodedata.normalize("NFKC", x).casefold().split()).rstrip(
                "。?!.,，"
            )
            for x in texts
        ]
    )


def isolate(tasks, known, *, families):
    """Use the custodian's groups, plus exact normalized prompt/trajectory checks."""
    for field in ("cluster", "trajectory"):
        require(
            not {t[field] for t in tasks}.intersection(t[field] for t in known),
            field + " crossed partitions",
        )
    if families:

        def groups(items):
            return {g for t in items for g in t["families"]}

        require(groups(tasks).isdisjoint(groups(known)), "family overlap")
    require(
        not {normalized(t) for t in tasks}.intersection(normalized(t) for t in known),
        "reused input",
    )


def public(track):
    """Always exclude the previous public tasks from an independent main set."""
    if track == "shopping":
        from experiments.m62.cases import cases

        return [
            dict(
                cluster=c.group,
                trajectory=c.id,
                key=dict(question=c.question, previous=c.previous),
            )
            for split in ("pilot", "dev", "history")
            for c in cases(split)
        ]
    from experiments.m63.cases import CASES

    return [
        dict(
            cluster=c.id.split("-")[0],
            trajectory=c.id,
            key=dict(turns=[dict(text=t.text, fault=t.fault) for t in c.turns]),
        )
        for c in CASES
    ]


def _source():
    directories = ["experiments/" + s for s in ("m64", "m63", "m62r", "m62", "m61")] + [
        "services/agent/shop_agent_stack"
    ]
    files = [
        p
        for d in directories
        for p in (ROOT / d).rglob("*.py")
        if not p.name.startswith("test_")
    ]
    files += [ROOT / "catalog/products.tsv", ROOT / "services/agent/requirements.lock"]
    return digest(
        {
            p.relative_to(ROOT).as_posix(): sha256(p.read_bytes()).hexdigest()
            for p in files
        }
    )


def _task(track, t):
    require(
        set(t) == {"task", "cluster", "trajectory", "stratum", "families", "key"},
        "task columns",
    )
    require(
        all(identifier(t[k]) for k in ("task", "cluster", "trajectory", "stratum")),
        "opaque identifiers",
    )
    require(
        type(t["families"]) is list
        and t["families"]
        and all(map(identifier, t["families"])),
        "family tags",
    )
    key = t["key"]
    if track == "long":
        require(set(key) == {"turns"} and 5 <= len(key["turns"]) <= 10, "turn count")
        from experiments.m63.cases import Turn

        for x in key["turns"]:
            require(
                set(x) == set(Turn.__dataclass_fields__) and x["fault"] in FAULTS,
                "turn fields",
            )
            require(
                all(
                    type(x[k]) is int and x[k] > 0
                    for k in ("goal_version", "version", "budget")
                ),
                "goal",
            )
            require(
                x["status"] in ("ready", "waiting", "clarify", "cancelled")
                and type(x["resume"]) is bool,
                "state",
            )
            require(isinstance(x["text"], str) and x["text"].strip(), "message")
            ids = [*x["required"], *x["optional"]]
            require(
                x["required"]
                and len(ids) <= 2
                and len(ids) == len(set(ids))
                and all(type(i) is int and 10001 <= i <= 10100 for i in ids),
                "long product",
            )
    else:
        require(
            {
                "question",
                "previous",
                "group",
                "expect",
                "filters",
                "targets",
                "evidence",
            }
            <= set(key)
            <= {
                "question",
                "previous",
                "group",
                "expect",
                "filters",
                "targets",
                "evidence",
                "expected_field",
                "allowed_products",
                "id",
                "raw",
                "common_ms",
            },
            "contract",
        )
        require(
            key["expect"] in ("match", "conflict", "unknown", "clarify", "over_budget"),
            "target",
        )
        require(
            isinstance(key["question"], str) and key["question"].strip(), "question"
        )
        require(
            all(
                type(i) is int and 10001 <= i <= 10100
                for k in ("previous", "targets", "evidence")
                for i in key[k]
            ),
            "seed ids",
        )
        require(
            all(
                rule["quote"]
                and rule["quote"] in key["question"]
                and rule["hard"] is True
                for rule in key["filters"]
            ),
            "unbound rule",
        )
    return dict(
        task=t["task"], cluster=t["cluster"], stratum=t["stratum"], seal=digest(t)
    )


def plan(track, tasks, *, scope="development", custody=(), registry=()):
    require(
        track in ROUTES and scope in ("development", "diagnostic", "independent"),
        "scope",
    )
    require(tasks and len({t["task"] for t in tasks}) == len(tasks), "unique tasks")
    manifest = [_task(track, t) for t in tasks]
    require(len(set(map(normalized, tasks))) == len(tasks), "duplicate input")
    if scope == "independent":
        require(
            len(custody) == 3
            and all(map(identifier, custody))
            and len({c.casefold() for c in custody}) == 3,
            "three distinct roles",
        )
        require(
            len(tasks) >= 60 and registry, "missing main sample or exclusion registry"
        )
        if track == "shopping":
            require(
                all(
                    type(t["key"].get("raw")) is list and "common_ms" in t["key"]
                    for t in tasks
                ),
                "freeze retrieval",
            )
        require(
            all(
                set(r) >= {"cluster", "trajectory", "key"}
                and (("turns" in r["key"]) == (track == "long"))
                for r in registry
            ),
            "wrong exclusion registry",
        )
        isolate(tasks, public(track) + list(registry), families=False)
    else:
        require(not custody and not registry, "public trial with custody")
    return dict(
        schema="M64.1",
        track=track,
        scope=scope,
        custody=list(custody),
        exclusion=digest(registry),
        isolation="template_only",
        source=_source(),
        routes=ROUTES[track],
        tasks=manifest,
        allocation=dict(Counter(t["stratum"] for t in tasks)),
        repeats=3,
        unit="task",
        resample="cluster",
        draws=10000,
        seed=6201,
        alpha=0.05,
        shopping_p95_ms=10000,
        shopping_p95_extra_ms=5000,
        long_cost_extra=0.20,
        min_gain=0.05,
        model_tokens_if_zero=0,
        max_reads_per_turn=5,
        timeout_ms=90000,
        retries=0,
        stop="first_hard_error",
        evidence="custodian"
        if scope == "independent"
        else ("archived_replay" if track == "shopping" else "offline_store"),
    )


def schedule(config):
    return [
        dict(task=t["task"], repeat=r + 1, arm=arm)
        for r in range(3)
        for i, t in enumerate(config["tasks"])
        for arm in (ARMS if (i + r) % 2 == 0 else ARMS[::-1])
    ]
