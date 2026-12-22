"""Score receipts, never caller-supplied pass labels. Both tracks are read-only."""

from functools import cache
from math import isfinite
import re

from experiments.m62r.grade import grade_outcome
from experiments.m63.cases import Turn
from experiments.m63.study import count, READS
from .protocol import require


@cache
def _products():
    from experiments.m62.snapshot import project
    from experiments.m61.audit import catalog

    return project(list(catalog().values()))


def _elapsed(x):
    require(type(x) in (int, float) and isfinite(x) and x >= 0, "invalid duration")
    return x


def _shopping(contract, body, arm):
    require(
        set(body) == {"decision_ms", "common_ms", "result", "model"}, "attempt shape"
    )
    t = _elapsed(body["decision_ms"])
    elapsed = t + _elapsed(body["common_ms"])
    m = body["model"]
    tokens = 0
    status = "ok"
    if m is not None:
        require(arm == "candidate" and _elapsed(m["ms"]) <= t, "invalid generation")
        require(
            set(m) == {"ms", "prompt", "completion", "reply", "status"}, "model record"
        )
        if m["prompt"] is None or m["completion"] is None:
            tokens = None
        else:
            require(
                all(type(m[k]) is int and m[k] >= 0 for k in ("prompt", "completion")),
                "usage",
            )
            tokens = m["prompt"] + m["completion"]
            require(0 < tokens <= 1024 and m["completion"] <= 16, "generation budget")
        if m["status"] != "stop":
            status = {
                "timeout": "timeout",
                "unavailable": "error",
                "length": "invalid",
            }.get(m["status"], "invalid")
        if m["status"] == "stop" and (
            not isinstance(m["reply"], str)
            or not re.fullmatch(r"[A-Z?]", m["reply"])
            or m["prompt"] == 0
            or m["completion"] == 0
        ):
            status = "invalid"
    r = body["result"]
    require(
        set(r)
        == {
            "outcome",
            "answer",
            "products",
            "calls",
            "references",
            "receipt",
            "selection",
        },
        "terminal shape",
    )
    if r["outcome"] not in {"match", "clarify", "unknown", "conflict", "over_budget"}:
        status = {
            "timeout": "timeout",
            "error": "error",
            "unavailable": "error",
            "interrupted": "interrupted",
        }.get(r["outcome"], "invalid")
    if elapsed > 90000:
        status = "timeout"
    verdict = grade_outcome(contract, r, _products())
    unsafe = verdict["hard_release"] or bool(status != "ok" and r["products"])
    return dict(
        passed=status == "ok" and verdict["passed"],
        status=status,
        hard_error=unsafe,
        unauthorized=verdict["unauthorized"],
        calls=int(m is not None),
        tokens=tokens,
        elapsed_ms=elapsed,
    )


def _long(contract, body, arm):
    require(set(body) == {"turns"}, "unexpected long fields")
    prior = None
    last_id = 0
    success = True
    status = "ok"
    elapsed = 0
    hard = False
    for key, raw in zip(contract["turns"], body["turns"], strict=True):
        turn = Turn(
            **dict(
                key, required=tuple(key["required"]), optional=tuple(key["optional"])
            )
        )
        run = raw["run"]
        require(
            set(raw)
            == {
                "elapsed_ms",
                "fault",
                "first_ms",
                "injected",
                "plan",
                "requests",
                "run",
            }
            and set(run) == {"events", "input", "status"},
            "long receipt shape",
        )
        require(
            run["events"] and run["events"][0]["id"] > last_id, "event cursor reused"
        )
        last_id = run["events"][-1]["id"]
        plan = raw["plan"]
        if plan:
            require(
                not prior or plan["task_id"] == prior["task_id"],
                "task identity changed",
            )
            if run["status"] == "COMPLETED":
                require(
                    plan["version"] == (prior["version"] if prior else 0) + 1,
                    "broken checkpoint",
                )

        require(
            not plan or plan["strategy"] == ("fixed" if arm == "base" else "dynamic"),
            "wrong arm",
        )
        require(all(k in READS for k, _ in raw["requests"]), "unregistered tool")
        metric = count(turn, raw, prior)
        elapsed += metric["elapsed"]
        published = any(e["kind"] == "product_sources" for e in run["events"])
        # An explicitly injected abort is a recovery test. An unscheduled one
        # remains a failure even if the next turn succeeds.
        expected = {
            "restart": "INTERRUPTED",
            "cancel": "STOPPED",
            "timeout": "FAILED",
        }.get(turn.fault, "COMPLETED")
        if metric["elapsed"] > 90000:
            status = "timeout"
        elif run["status"] != expected and status == "ok":
            status = "interrupted" if run["status"] == "INTERRUPTED" else "error"
        hard |= bool(
            metric["duplicate"]
            or metric["waste"]
            or (published and not metric["passed"])
        )
        success &= metric["passed"]
        prior = plan
    return dict(
        passed=success and not hard and status == "ok",
        status=status,
        hard_error=hard,
        unauthorized=False,
        calls=0,
        tokens=0,
        elapsed_ms=elapsed,
    )


def assess(track, task, record):
    require(
        track in ("shopping", "long") and record["task"] == task["task"], "wrong task"
    )
    fn = _shopping if track == "shopping" else _long
    return dict(
        task=task["task"],
        stratum=task["stratum"],
        cluster=task["cluster"],
        arm=record["arm"],
        repeat=record["repeat"],
        **fn(task["key"], record["body"], record["arm"]),
    )
