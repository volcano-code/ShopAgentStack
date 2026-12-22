"""Per-session read-only plan checkpoint. Caller holds the SQLite transaction."""

import json


def load(db, sid, error):
    from .task_plan import TaskState

    # Check the terminal event, not just the presence of a plan payload. A
    # truncated log or a plan pointing into another session cannot be resumed.
    row = db.execute("""
        SELECT p.version, p.payload, e.payload AS receipt
        FROM task_plans p
        LEFT JOIN runs r ON r.id=p.run_id AND r.session_id=p.session_id AND r.status='COMPLETED'
        LEFT JOIN events e ON e.run_id=r.id AND e.id=p.event_id AND e.kind='state'
          AND e.id=(SELECT MAX(id) FROM events WHERE run_id=r.id)
        WHERE p.session_id=?""", (sid,)).fetchone()
    if row is None:
        return None
    try:
        state = TaskState.load(json.loads(row["payload"]))
        receipt = json.loads(row["receipt"])
        if (state.version == row["version"] and isinstance(receipt, dict)
                and receipt.get("status") == "COMPLETED"
                and receipt.get("task_version") == state.version):
            return state
    except (TypeError, ValueError, RecursionError):
        pass
    raise error("任务检查点与完成记录不一致，请重新发起选购")


def save(db, sid, rid, event_id, plan, expected, now, error):
    from .task_plan import TaskState

    if expected is None and plan is None:
        # A successful unrelated turn leaves no implicit shopping goal.
        db.execute("DELETE FROM task_plans WHERE session_id=?", (sid,))
        return
    old = load(db, sid, error)
    if type(expected) is not int or expected != (old.version if old else 0):
        raise error("任务版本已变化，请刷新会话")
    if plan is None:
        # A request for clarification does not change the paused objective.
        if old and old.status in ("waiting", "clarify"):
            db.execute("UPDATE task_plans SET waiting_since=? WHERE session_id=?", (now, sid))
        return
    try:
        state = TaskState.load(plan)
    except (TypeError, ValueError):
        raise error("任务检查点无效") from None
    fresh = state.task_id == rid and state.step == state.goal_version == 1
    continuation = (old and old.status != "cancelled" and state.task_id == old.task_id
                    and state.strategy == old.strategy and state.step == old.step + 1
                    and old.goal_version <= state.goal_version <= old.goal_version + 1)
    if state.version != expected + 1 or not (fresh or continuation):
        raise error("任务版本与本轮不匹配")
    db.execute("""
        INSERT INTO task_plans(session_id, run_id, event_id, version, payload, waiting_since)
        VALUES(?,?,?,?,?,?)
        ON CONFLICT(session_id) DO UPDATE SET
          run_id=excluded.run_id, event_id=excluded.event_id, version=excluded.version,
          payload=excluded.payload, waiting_since=excluded.waiting_since
        """, (sid, rid, event_id, state.version, json.dumps(state.dump(), ensure_ascii=False),
              now if state.status in ("waiting", "clarify") else None))


def admission_wait(db, sid, now):
    row = db.execute("SELECT waiting_since FROM task_plans "
                     "WHERE session_id=? AND waiting_since IS NOT NULL", (sid,)).fetchone()
    if not row:
        return {}
    db.execute("UPDATE task_plans SET waiting_since=NULL WHERE session_id=?", (sid,))
    return {"user_wait_ms": max(0, round((now - row["waiting_since"]) * 1000))}
