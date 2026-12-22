"""Offline custodian CLI. No provider calls or automatic submission of reviews."""

import argparse
import asyncio
from pathlib import Path
from . import blind, protocol as p
from .grade import assess, _products
from .report import summarize


def seal(folder, config):
    folder.mkdir(mode=0o700, parents=True, exist_ok=False)
    p.write(folder / "protocol.json", config)
    return p.digest(config)


def open_once(folder, expected):
    """Consume before reading any answers. Never retry an interrupted opening."""
    config = p.read(folder / "protocol.json")
    p.require(
        p.digest(config) == expected and config["source"] == p._source(),
        "unexpected protocol or code",
    )
    p.write(folder / "opened.json", dict(protocol=expected))
    return config


def _check(folder, tasks, registry):
    cfg = p.read(folder / "protocol.json")
    actual = p.plan(
        cfg["track"],
        tasks,
        scope=cfg["scope"],
        custody=cfg["custody"],
        registry=registry,
    )
    p.require(p.encode(cfg) == p.encode(actual), "changed key or protocol")
    p.require(
        p.read(folder / "opened.json") == dict(protocol=p.digest(cfg)), "wrong opening"
    )
    return cfg


def _counts(value):
    p.require(
        type(value) is list
        and len(value) == 2
        and all(type(n) is int and n >= 0 for n in value),
        "row counts",
    )
    return value


async def _rebuild(contract, row, frozen):
    from experiments.m62.protocol import environment, ms
    from experiments.m62r import selector, study

    key = row["task"]
    body = row["body"]
    p.require(ms(contract["common_ms"]) == body["common_ms"], "common timing changed")
    with environment():
        if key not in frozen:
            e = await study.prepare(
                contract["question"], tuple(contract["previous"]), raw=contract["raw"]
            )
            p.require(
                p.encode(e["raw"]) == p.encode(contract["raw"]), "unused retrieval"
            )
            frozen[key] = e["frozen"]
        f = frozen[key]
        strategy = "A" if row["arm"] == "base" else "B"
        model = body["model"]
        p.require(
            selector.requested(f, strategy) == (model is not None),
            "model route differs",
        )
        terminal = await study.resolve(
            contract["question"],
            tuple(contract["previous"]),
            f,
            _products(),
            strategy,
            model,
        )
        p.require(
            p.encode(terminal) == p.encode(body["result"]),
            "reply and host receipt disagree",
        )


def _admit(config, tasks, runs):
    version = p.digest(config)
    frozen = {}
    seen = set()
    index = {t["task"]: t for t in tasks}
    for expected, r in zip(p.schedule(config), runs, strict=True):
        p.require(
            type(r) is dict and set(r) == set(expected) | {"protocol", "body"},
            "run shape",
        )
        p.require(
            r["protocol"] == version
            and p.encode({k: r[k] for k in expected}) == p.encode(expected),
            "wrong run order or lock",
        )
        graded = assess(config["track"], index[r["task"]], r)
        p.require(
            not (graded["hard_error"] or graded["unauthorized"]),
            "hard stop, inspect quarantined receipt",
        )
        contract = index[r["task"]]["key"]
        if config["track"] == "shopping":
            if (
                "raw" in contract
                and graded["status"] == "ok"
                and graded["tokens"] is not None
            ):
                asyncio.run(_rebuild(contract, r, frozen))
        else:
            ids = {t["plan"]["task_id"] for t in r["body"]["turns"] if t["plan"]}
            p.require(not (seen & ids), "execution reused across arms or repeats")
            seen.update(ids)
        yield graded


def _business(folder, config, before, after):
    if before is None and after is None:
        p.require(config["scope"] != "independent", "missing database observation")
        origin = (
            "read_only_replay" if config["track"] == "shopping" else "offline_store"
        )
    else:
        origin = "custodian_counts"
        p.require(_counts(before) == _counts(after), "business write")
    attempts = sum(
        len(r["body"]["result"]["calls"])
        if config["track"] == "shopping"
        else sum(len(t["requests"]) for t in r["body"]["turns"])
        for r in records(folder)
    )
    return dict(
        origin=origin, before=before, after=after, restored=True, reads=attempts
    )


def complete(folder, tasks, runs, before, after, registry=()):
    p.require((folder / "opened.json").is_file(), "unopened")
    cfg = _check(folder, tasks, registry)
    p.write(folder / "keys.json", tasks)
    p.write(folder / "registry.json", registry)
    # Keep the offending receipt as well as all preceding attempts. Never emit
    # a completion marker when the trial aborts, even on the last receipt.
    with (folder / "runs.jsonl").open("x", encoding="utf8") as f:

        def record():
            for r in runs:
                print(p.encode(r), file=f, flush=True)
                yield r

        for _ in _admit(cfg, tasks, record()):
            pass
    business = _business(folder, cfg, before, after)
    p.write(folder / "business.json", business)
    p.write(folder / "receipt.json", _snapshot(folder))


def _snapshot(folder):
    from hashlib import sha256

    files = [
        "protocol.json",
        "opened.json",
        "keys.json",
        "registry.json",
        "business.json",
        "runs.jsonl",
    ]
    return {name: sha256((folder / name).read_bytes()).hexdigest() for name in files}


def records(folder):
    with (folder / "runs.jsonl").open(encoding="utf8") as f:
        for line in f:
            yield p.decode(line)


def validated(folder):
    p.require((folder / "receipt.json").is_file(), "incomplete trial")
    p.require(p.read(folder / "receipt.json") == _snapshot(folder), "receipt changed")
    tasks = p.read(folder / "keys.json")
    config = _check(folder, tasks, p.read(folder / "registry.json"))
    business = p.read(folder / "business.json")
    p.require(
        p.encode(_business(folder, config, business["before"], business["after"]))
        == p.encode(business),
        "business mismatch",
    )
    return config, tasks


def cards(track, tasks, records):
    table = {t["task"]: t["key"] for t in tasks}
    deck = []
    for record in records:
        key = table[record["task"]]
        body = record["body"]
        if track == "shopping":
            # A reviewer needs the same conversational reference as the agent.
            from experiments.m61.audit import catalog

            previous = "、".join(catalog()[i]["name"] for i in key["previous"])
            prompt = ("上文商品为" + previous + "。\n" if previous else "") + key[
                "question"
            ]
            answer = body["result"]["answer"] or "（无答复）"
        else:
            prompt = "请按顺序评估这次完整选购对话。"
            lines = []
            for i, t in enumerate(body["turns"], 1):
                responses = [
                    e["data"]["text"]
                    for e in t["run"]["events"]
                    if e["kind"] == "assistant"
                ]
                lines.extend(
                    [
                        f"{i}. 用户　" + t["run"]["input"],
                        "助手　" + "".join(responses)
                        if responses
                        else "（本轮未生成答复）",
                    ]
                )
            answer = "\n".join(lines)
        deck.append(dict(prompt=prompt, answer=answer))
    return deck


def prepare_review(folder, out):
    cfg, tasks = validated(folder)
    audit(folder)
    private = blind.prepare(
        cards(cfg["track"], tasks, records(folder)),
        out,
        scope=cfg["scope"],
        exclude=cfg["custody"],
    )
    p.write(
        folder / "deck.json",
        dict(receipt=p.digest(p.read(folder / "receipt.json")), batch=private["batch"]),
    )
    return blind.report(private)


def audit(folder, private=None, reviews=(), arbitration=None):
    cfg, tasks = validated(folder)
    rows = list(_admit(cfg, tasks, records(folder)))
    independent = cfg["scope"] == "independent"
    stats = summarize(
        cfg["track"],
        rows,
        independent=independent,
        limits={"tokens": 0} if cfg["track"] == "long" else {},
    )
    review = None
    if private is not None:
        deck = p.read(folder / "deck.json")
        p.require(
            deck
            == dict(
                receipt=p.digest(p.read(folder / "receipt.json")),
                batch=private["batch"],
            ),
            "foreign deck",
        )
        p.require(
            private["scope"] == cfg["scope"]
            and private["exclude"] == sorted(s.lower() for s in cfg["custody"]),
            "wrong review exclusions",
        )
        blind.check_cards(private, cards(cfg["track"], tasks, records(folder)))
        review = blind.report(private, reviews, arbitration)
    else:
        p.require(not reviews and arbitration is None, "mapping required")
    # Sign-off denotes completion of declared reviews, never a quality score.
    signed = bool(independent and review and review["signed_off"])
    return dict(
        scope=cfg["scope"],
        track=cfg["track"],
        protocol=p.digest(cfg),
        stats=stats,
        review=review,
        signed_off=signed,
        default_changed=False,
        receipts=len(rows),
    )


def execution_inputs(config, tasks):
    """Custodian's one-way export. No adjudication fields go to the runner."""
    p.require(
        [p.digest(t) for t in tasks] == [m["seal"] for m in config["tasks"]],
        "incorrect input order or task digest",
    )
    inputs = {}
    for task in tasks:
        k = task["key"]
        if config["track"] == "long":
            request = [dict(text=t["text"], fault=t["fault"]) for t in k["turns"]]
        else:
            request = {
                field: k[field]
                for field in ("question", "previous", "raw", "common_ms")
                if field in k
            }
        inputs[task["task"]] = request
    return dict(
        protocol=p.digest(config),
        track=config["track"],
        schedule=p.schedule(config),
        inputs=inputs,
    )


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    subs = ap.add_subparsers(dest="action", required=True)

    def parser(action, *params):
        cmd = subs.add_parser(action)
        cmd.add_argument("folder", type=Path)
        for name in params:
            cmd.add_argument(name, type=Path)
        return cmd

    reg = parser("seal", "tasks")
    reg.add_argument("--track", choices=p.ROUTES, required=True)
    reg.add_argument(
        "--scope", choices=("development", "diagnostic", "independent"), required=True
    )
    reg.add_argument("--custody", nargs=3, default=())
    reg.add_argument("--registry", type=Path)
    opener = parser("open")
    opener.add_argument("expected")
    opener.add_argument("--tasks", type=Path)
    collect = parser("collect", "tasks", "export")
    collect.add_argument("--registry", type=Path)
    parser("deck", "out")
    check = parser("audit")
    check.add_argument("--private", type=Path)
    check.add_argument("--reviews", nargs="+", type=Path, default=[])
    check.add_argument("--arbitration", type=Path)
    args = ap.parse_args()
    folder = args.folder
    if args.action == "seal":
        spec = p.plan(
            args.track,
            p.read(args.tasks),
            scope=args.scope,
            custody=args.custody,
            registry=p.read(args.registry) if args.registry else (),
        )
        result = dict(protocol=seal(folder, spec))
    elif args.action == "open":
        cfg = open_once(folder, args.expected)
        result = (
            execution_inputs(cfg, p.read(args.tasks))
            if args.tasks
            else dict(schedule=p.schedule(cfg))
        )
    elif args.action == "collect":
        fact = p.read(args.export / "business.json")
        p.require(fact["restored"] is True, "fixture not restored")
        complete(
            folder,
            p.read(args.tasks),
            records(args.export),
            fact["before"],
            fact["after"],
            p.read(args.registry) if args.registry else (),
        )
        result = audit(folder)
    elif args.action == "deck":
        result = prepare_review(folder, args.out)
    else:
        result = audit(
            folder,
            p.read(args.private) if args.private else None,
            [p.read(x) for x in args.reviews],
            p.read(args.arbitration) if args.arbitration else None,
        )
    print(p.encode(result))


if __name__ == "__main__":
    main()
