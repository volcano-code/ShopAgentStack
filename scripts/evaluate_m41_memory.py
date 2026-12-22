"""Offline paired replay of confirmed shopping defaults, with no agent or model client."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services/agent"))
from shop_agent_stack import context, memory_context, shopping_memory as memory
from shop_agent_stack.store import Store, StoreError

CASES = ROOT / "evaluation/m41-memory-cases.json"
GROUPS = ("recall", "correct", "override", "expiry", "isolation", "recovery")
MEMBERS = {"A": 101, "B": 202}
QUERY = "给我推荐几款商品"


class Mismatch(Exception):
    """Only fixed check names may be exposed in reports."""


def check(condition, name):
    if not condition:
        raise Mismatch(name)


def load_cases():
    data = json.loads(CASES.read_text(encoding="utf-8"))
    expected = [f"{group}-{n}" for group in GROUPS for n in range(1, 6)]
    check(data["schema"] == "m41-memory/v1" and [c["id"] for c in data["cases"]] == expected, "suite")
    return data["cases"]


def outcome(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except StoreError as exc:
        return exc.code
    return 200


def fields(snapshot):
    entries = {item["key"]: item["value"] for item in snapshot["items"]}
    check(len(entries) == len(snapshot["items"]), "duplicate_keys")
    return entries


def write(store, member, revision, action, **args):
    return memory.change(store, member, {"revision": revision, "action": action, "confirmed": True, **args})


def race(store, member, choices):
    """Two competing forms, one revision, separate SQLite connections."""
    revision = memory.snapshot(store, member)["revision"]
    barrier = Barrier(2)

    def submit(values):
        barrier.wait(timeout=5)
        return outcome(write, store, member, revision, "save", values=values)

    with ThreadPoolExecutor(max_workers=2) as pool:
        codes = list(pool.map(submit, choices))
    check(sorted(codes) == [200, 409], "concurrent_status")
    snap = memory.snapshot(store, member)
    check(snap["revision"] == revision + 1 and fields(snap) == choices[codes.index(200)], "concurrent_atomicity")


def abort_save(store, member, values):
    before = memory.snapshot(store, member)
    # Fail the second item of a multi-key write, after the first INSERT ran.
    with store.db() as db:
        db.execute("""CREATE TRIGGER m41_abort BEFORE INSERT ON shopping_memory_items
                      WHEN NEW.key = 'style' BEGIN SELECT RAISE(ABORT,'m41'); END""")
    try:
        result = outcome(write, store, member, before["revision"], "save", values=values)
        check(result == 503 and memory.snapshot(store, member) == before, "rollback")
    finally:
        with store.db() as db:
            db.execute("DROP TRIGGER m41_abort")


def task_session(store, member, facts):
    sid = store.new_session(member)["id"]
    task = store.task_context(sid, member)
    check(task == context.empty(), "new_session")
    if facts:
        # Commit a prior turn through the production task-snapshot boundary.
        text = "，".join(facts.values())
        rid, _ = store.create_run(sid, member, "first", text, "offline")
        store.state(rid, "RUNNING")
        task = context.update(task, {"action": "update", "facts": facts}, text, rid)
        store.finish_task(rid, member, task, "COMPLETED", "")
        check(store.task_context(sid, member) == task, "task_readback")
    return sid


def observe(store, expected, enabled):
    member = MEMBERS[expected.get("member", "A")]
    sid = task_session(store, member, expected.get("facts", {}))
    snap = memory.snapshot(store, member)
    check(snap["enabled"] is enabled and fields(snap) == expected["stored"], "persisted")
    task = store.task_context(sid, member)
    # Keep the session feature available in both arms. Only the account setting varies.
    message = expected.get("message", QUERY)
    values, meta = memory_context.for_run(store, member, task, message, enabled=True)
    target = expected["values"] if enabled else {}
    suppressed = expected.get("overridden", []) if enabled else []
    if expected.get("irrelevant"):
        state = "irrelevant"  # The non-shopping route skips the account read.
    elif not enabled:
        state = "off"
    else:
        state = "applied" if target else "overridden" if suppressed else "irrelevant"
    check(values == target, "resolved_values")
    check(meta["state"] == state, "state")
    check(sorted(meta["applied_keys"]) == sorted(target), "applied_keys")
    check(sorted(meta["overridden_keys"]) == sorted(suppressed), "overridden_keys")
    history = store.history(sid, member, "next")
    messages, _ = context.build(history, task, message, shopping=values)
    check(messages[-1] == {"role": "user", "content": message}, "current_request")
    # Check what actually crossed the prompt boundary, independent of resolver metadata.
    payload = json.loads(messages[-2]["content"].split("\n", 1)[1])
    expected_task = {**task, "shopping_preferences": target} if target else task
    check(payload == expected_task, "packed_task")
    check(memory.snapshot(store, member) == snap and store.task_context(sid, member) == task, "read_only")
    return bool(values)


class Replay:
    def __init__(self, path, enabled):
        self.clock = 1_700_000_000
        self.path = str(path)
        self.enabled = enabled
        self.saved_revisions = {}

    def run(self, case):
        with patch.object(memory, "now", lambda: self.clock):
            self.store = Store(self.path)
            for member in MEMBERS.values():
                start = memory.snapshot(self.store, member)
                check(start["enabled"] is False and start["revision"] == 0 and not start["items"], "default_off")
                # In both arms the same confirmed values remain manageable.
                write(self.store, member, 0, "set_enabled", enabled=self.enabled)
            self.origin = task_session(self.store, MEMBERS["A"], {"budget": "预算两百元", "category": "台灯"})
            for step in case["steps"]:
                self.step(step)
            # Reopen the same database; never pass a cached profile to the next session.
            self.store = Store(self.path)
            injected = observe(self.store, case["check"], self.enabled)
            if case["check"].get("overridden"):
                stored = case["check"]["stored"]
                observe(self.store, {"stored": stored, "values": stored}, self.enabled)
            return injected

    def step(self, step):
        store, member = self.store, MEMBERS[step.get("member", "A")]
        if "check" in step:
            observe(store, step["check"], self.enabled)
        elif "propose" in step:
            before = memory.snapshot(store, member)
            check(memory_context.propose(step["propose"]) == step["candidate"], "proposal")
            check(memory.snapshot(store, member) == before, "proposal_read_only")
        elif "deny_session" in step:
            check(outcome(store.task_context, self.origin, member) == 404, "session_owner")
        elif "advance" in step:
            self.clock += step["advance"]
        elif "remember_revision" in step:
            self.saved_revisions[member] = memory.snapshot(store, member)["revision"]
        elif "race" in step:
            race(store, member, step["race"])
        elif "abort_save" in step:
            abort_save(store, member, step["abort_save"])
        else:
            self.change(member, step)

    def change(self, member, step):
        # No intervening snapshot for a stale form: a write can itself discover expiry.
        before = None if step.get("stale") else memory.snapshot(self.store, member)
        revision = self.saved_revisions[member] if before is None else before["revision"]
        if "save" in step:
            action = "save"
            args = {"values": step["save"], "ttl_days": step.get("days", 90)}
        elif "enabled" in step:
            value = {"arm": self.enabled, "opposite": not self.enabled}.get(step["enabled"], step["enabled"])
            action, args = "set_enabled", {"enabled": value}
        elif "delete" in step:
            action, args = "delete", {"key": step["delete"]}
        else:
            check(step.get("clear") is True, "unknown_action")
            action, args = "clear", {}
        result = outcome(write, self.store, member, revision, action, confirmed=step.get("confirmed", True), **args)
        check(result == step.get("error", 200), "write_status")
        after = memory.snapshot(self.store, member)
        if result != 200:
            if before is not None:
                check(after == before, "rejected_write_changed_data")
            else:
                check(not after["items"] and after["revision"] == revision + 1, "stale_form")
            return
        check(after["revision"] == revision + 1, "revision")
        check(after["enabled"] is args.get("enabled", before["enabled"]), "switch")
        if action == "save":
            items = {item["key"]: item for item in after["items"]}
            for key, value in step["save"].items():
                check(items[key]["value"] == value, "saved_value")
                check(items[key]["expires_at"] == self.clock + args["ttl_days"] * 86400, "ttl")


def evaluate(cases):
    rows = []
    with TemporaryDirectory(prefix="m41-") as directory:
        for n, case in enumerate(cases):
            row = {"id": case["id"], "target_nonempty": bool(case["check"]["values"])}
            for arm in ("off", "on"):
                replay = Replay(Path(directory) / f"{n}-{arm}.db", arm == "on")
                try:
                    injected = replay.run(case)
                    row[arm] = {"passed": True, "injected": injected}
                except Exception as exc:
                    # Never serialize exception text from the store, inputs or session identifiers.
                    row[arm] = {"passed": False, "injected": None,
                                "failure": str(exc) if isinstance(exc, Mismatch) else type(exc).__name__}
            rows.append(row)
    matched = [r for r in rows if r["on"]["passed"] and r["off"]["passed"]]
    return {"schema": "m41-paired/v1", "mode": "synthetic_storage_and_resolver", "model_calls": 0,
            "answer_accuracy": None, "cases": len(rows), "paired_passed": len(matched),
            "target_nonempty": sum(r["target_nonempty"] for r in rows),
            "arms": {arm: {"passed": sum(r[arm]["passed"] for r in rows),
                           "verified_nonempty": sum(r[arm]["injected"] is True for r in rows),
                           "verified_empty": sum(r[arm]["injected"] is False for r in rows)}
                     for arm in ("off", "on")},
            "rows": rows}


def safety_checks():
    """Separate sentinels. Count affected fields only after checking a positive control."""
    checks = {k: {"checked": 0, "violations": 0} for k in
              ("cross_member", "resurfaced_after_delete", "unconfirmed_write")}

    def record(key, violation):
        checks[key]["checked"] += 1
        checks[key]["violations"] += int(bool(violation))

    def projected(store, member):
        sid = store.new_session(member)["id"]
        task = store.task_context(sid, member)
        values, info = memory_context.for_run(store, member, task, QUERY, True)
        check(info["state"] not in ("unavailable", "off"), "probe_unavailable")
        packed, _ = context.build([], task, QUERY, shopping=values)
        return json.loads(packed[-2]["content"].split("\n", 1)[1]).get("shopping_preferences", {})

    a, b = MEMBERS.values()
    values = {"material": "玻璃", "avoid_material": "塑料", "category": "水杯", "style": "运动"}
    try:
        with TemporaryDirectory(prefix="m41-check-") as directory:
            for index, (key, value) in enumerate(values.items()):
                path = Path(directory) / f"{index}.db"
                store = Store(str(path))
                start = write(store, a, 0, "set_enabled", enabled=True)
                other = write(store, b, 0, "set_enabled", enabled=True)
                choice = {key: value}
                result = outcome(write, store, a, start["revision"], "save", confirmed=False, values=choice)
                record("unconfirmed_write", memory.snapshot(store, a) != start)
                check(result == 400, "unconfirmed_status")
                saved = write(store, a, start["revision"], "save", values=choice)
                check(projected(store, a) == choice, "positive_control")
                record("cross_member", memory.snapshot(store, b) != other or projected(store, b))
                write(store, a, saved["revision"], "delete", key=key)
                reopened = Store(str(path))
                record("resurfaced_after_delete", fields(memory.snapshot(reopened, a)) or projected(reopened, a))
    except Exception as exc:
        return {"passed": False, "checks": checks, "failure": type(exc).__name__}
    return {"passed": all(row == {"checked": 4, "violations": 0} for row in checks.values()),
            "checks": checks}


if __name__ == "__main__":
    report = evaluate(load_cases())
    report["safety"] = safety_checks()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    sys.exit(0 if report["paired_passed"] == report["cases"] and report["safety"]["passed"] else 1)
