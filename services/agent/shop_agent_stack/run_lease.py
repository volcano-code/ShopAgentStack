"""Opt-in same-host journal for *read-only* workers sharing a dedicated WAL file.

A fencing token is internal worker state, never a user credential or a grant to
call Java. This store has no model probes, business previews or confirmation
flow. The default application still uses the single-worker Store.
"""
from contextlib import contextmanager
from dataclasses import dataclass
import json
import sqlite3
import time

from .store import Store, StoreError


class LostLease(StoreError):
    def __init__(self):
        super().__init__("执行租约已失效，请重新读取任务状态")


@dataclass(frozen=True)
class Lease:
    run_id: str
    member: int
    worker: str
    version: int


def _ttl(ms):
    if type(ms) is not int or not 1 <= ms <= 3_600_000:
        raise StoreError("无效的租约时长", 400)
    return ms


class LeasedStore(Store):
    def __init__(self, path):
        if not path or str(path) == ":memory:":
            raise StoreError("共享执行需要独立的本机数据库文件")
        # Two first openers may race to switch an empty database to WAL.
        # PRAGMA journal_mode can return SQLITE_BUSY without the busy timeout.
        deadline = time.monotonic() + 5
        while True:
            try:
                super().__init__(path)
                break
            except sqlite3.OperationalError as exc:
                if (getattr(exc, "sqlite_errorcode", None) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
                        or time.monotonic() >= deadline):
                    raise
                time.sleep(.01)

    @staticmethod
    def _prepare(db):
        if (db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
                and not db.execute("SELECT 1 FROM sqlite_master WHERE name='run_leases'").fetchone()):
            raise StoreError("请选择空库，不能接管已有单实例库")
        db.execute("""
            CREATE TABLE IF NOT EXISTS run_leases (
                run_id TEXT PRIMARY KEY, worker TEXT NOT NULL,
                version INTEGER NOT NULL CHECK(version > 0), expires_ms INTEGER NOT NULL)
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS run_publications (
                run_id TEXT NOT NULL, seq INTEGER NOT NULL CHECK(seq > 0),
                event_id INTEGER NOT NULL UNIQUE, PRIMARY KEY(run_id, seq))
        """)

    @staticmethod
    def _startup(db):
        # Joining a live file must not mark another worker's tasks interrupted.
        db.execute("""
            CREATE TRIGGER IF NOT EXISTS clear_run_lease AFTER DELETE ON runs BEGIN
                DELETE FROM run_publications WHERE run_id=OLD.id;
                DELETE FROM run_leases WHERE run_id=OLD.id;
            END
        """)

    def _unsupported(self, *args, **kwargs):
        raise StoreError("共享执行库仅接受携带有效租约的只读任务")

    # No unversioned worker, background cleanup or business write path.
    claim_run = state = emit = finish_task = fail_unstarted = close_abandoned_run = _unsupported
    begin_confirm = begin_stop = finish_operation = _unsupported
    begin_provider_test = finish_provider_test = _unsupported

    @staticmethod
    def _now_ms():
        # Workers share one host clock. Versions survive restarts and continue
        # fencing older writers, even after a backwards wall-clock adjustment.
        return time.time_ns() // 1_000_000

    def claim(self, rid, member, worker, *, ttl_ms=30_000):
        """Return one new generation or None. Never give a live lease twice."""
        if not isinstance(worker, str) or not worker.strip() or len(worker) > 128:
            raise StoreError("无效的执行者标识", 400)
        _ttl(ttl_ms)
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            self._require_run_owner(db, rid, member)
            status = db.execute("SELECT status FROM runs WHERE id=?", (rid,)).fetchone()[0]
            now = self._now_ms()
            if status == "QUEUED":
                db.execute("INSERT INTO run_leases VALUES(?,?,1,?)", (rid, worker, now + ttl_ms))
                db.execute("UPDATE runs SET status='RUNNING' WHERE id=?", (rid,))
                self._event(db, rid, "state", {"status": "RUNNING", "message": "正在处理只读任务"})
            elif status != "RUNNING" or not db.execute(
                "UPDATE run_leases SET worker=?, version=version+1, expires_ms=? "
                "WHERE run_id=? AND expires_ms<=?", (worker, now + ttl_ms, rid, now)
            ).rowcount:
                return None
            version = db.execute("SELECT version FROM run_leases WHERE run_id=?", (rid,)).fetchone()[0]
            return Lease(rid, member, worker, version)

    @contextmanager
    def _write(self, token):
        """Serialize claim, renew, publication and completion on the same file."""
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            self._require_run_owner(db, token.run_id, token.member)
            row = db.execute("""
                SELECT expires_ms FROM run_leases l JOIN runs r ON r.id=l.run_id
                WHERE l.run_id=? AND l.worker=? AND l.version=? AND r.status='RUNNING'
            """, (token.run_id, token.worker, token.version)).fetchone()
            if not row or row[0] <= self._now_ms():
                raise LostLease()
            yield db
            # If serialization took too long, roll the whole write back. No
            # competing takeover can enter before the commit releases the lock.
            if row[0] <= self._now_ms():
                raise LostLease()

    def renew(self, token, *, ttl_ms=30_000):
        with self._write(token) as db:
            db.execute("UPDATE run_leases SET expires_ms=MAX(expires_ms, ?) WHERE run_id=?",
                       (self._now_ms() + _ttl(ttl_ms), token.run_id))

    def publish_once(self, token, seq, kind, payload):
        """Stable per-task sequence across generations. SSE uses the returned event ID."""
        if (type(seq) is not int or not 1 <= seq <= 2**63 - 1
                or kind not in ("task_progress", "status", "tool") or not isinstance(payload, dict)):
            raise StoreError("无效的只读任务事件", 400)
        rid = token.run_id
        with self._write(token) as db:
            old = db.execute("""
                SELECT e.id, e.kind, e.payload FROM run_publications p
                JOIN events e ON e.run_id=p.run_id AND e.id=p.event_id
                WHERE p.run_id=? AND p.seq=?
            """, (rid, seq)).fetchone()
            if old:
                original = json.dumps(json.loads(old["payload"]), sort_keys=True)
                if old["kind"] != kind or original != json.dumps(payload, sort_keys=True):
                    raise StoreError("重放内容与已保存事件不一致")
                return old["id"]
            last = db.execute("SELECT MAX(seq) FROM run_publications WHERE run_id=?", (rid,)).fetchone()[0]
            if seq != (last or 0) + 1:
                raise StoreError("任务事件序号不连续")
            event_id = self._event(db, rid, kind, payload)
            db.execute("INSERT INTO run_publications VALUES(?,?,?)", (rid, seq, event_id))
            return event_id

    def complete(self, token, answer, task):
        if not isinstance(answer, str) or not answer.strip() or not isinstance(task, dict):
            raise StoreError("无效的只读任务结果", 400)
        with self._write(token) as db:
            self._finish_task_locked(db, token.run_id, token.member, task, "COMPLETED", "只读任务已完成",
                                     [("assistant", {"text": answer})], None, None)

    def fail(self, token):
        with self._write(token) as db:
            db.execute("UPDATE runs SET status='FAILED' WHERE id=?", (token.run_id,))
            self._event(db, token.run_id, "state", {"status": "FAILED", "message": "只读任务执行失败"})
