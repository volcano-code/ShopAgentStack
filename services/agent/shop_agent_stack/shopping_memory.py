"""Confirmed shopping defaults only. Never inspect runs, task context or credentials."""
import sqlite3
import time

from .store import StoreError


OPTIONS: dict[str, list[str]] = {
    "material": ["不锈钢", "玻璃", "陶瓷", "塑料", "木质", "硅胶"],
    "avoid_material": ["不锈钢", "玻璃", "陶瓷", "塑料", "木质", "硅胶"],
    "style": ["简约", "复古", "运动", "可爱"],
    "category": ["水杯", "耳机", "背包", "键盘", "台灯"],
}
SCENES = ("desk", "commute", "hike")
SCOPE_SCENES = ("any", *SCENES)
RECIPIENTS = ("self", "father", "mother", "friend")
_SCOPE_KEYS = {"recipient", "category", "scene"}
_SCOPE_VALUES = ("material", "avoid_material", "style")
_DAY = 86400
_UNAVAILABLE = "购物偏好暂时不可用，请稍后重试"


def now() -> int:
    return int(time.time())


def valid_values(values) -> bool:
    return (isinstance(values, dict)
            and all(isinstance(v, str) and v in OPTIONS.get(k, ()) for k, v in values.items())
            and ("material" not in values or values["material"] != values.get("avoid_material")))


def _scope_key_valid(record):
    return (record.get("recipient") in RECIPIENTS
            and record.get("category") in OPTIONS["category"]
            and record.get("scene") in SCOPE_SCENES)


def _scope_values_valid(values):
    return (bool(values) and valid_values(values)
            and all(k in _SCOPE_VALUES for k in values))


def _validate(command: dict):
    """Reject type coercion (including 1 as confirmation) and irrelevant fields."""
    invalid = StoreError("请确认购物偏好并检查选项和有效期", 400)
    if (type(command) is not dict or command.get("confirmed") is not True
            or type(command.get("revision")) is not int or command["revision"] < 0):
        raise invalid
    fields = command.keys() - {"action", "revision", "confirmed"}
    action = command.get("action")
    if action == "save":
        ttl = command.get("ttl_days", 90)
        if (not fields <= {"values", "ttl_days", "enabled"}
                or not command.get("values") or not valid_values(command["values"])
                or type(ttl) is not int or ttl not in (30, 90, 180)
                or command.get("enabled", True) is not True):
            raise invalid
    elif action in ("save_scope", "delete_scope"):
        if not _scope_key_valid(command):
            raise invalid
        if action == "save_scope":
            if (fields != _SCOPE_KEYS | {"values", "ttl_days", "enabled"}
                    or command["enabled"] is not True
                    or type(command["ttl_days"]) is not int
                    or command["ttl_days"] not in (30, 90, 180)
                    or not _scope_values_valid(command["values"])):
                raise invalid
        elif fields != _SCOPE_KEYS:
            raise invalid
    elif action in ("save_scene", "delete_scene"):
        if command.get("scene") not in SCENES:
            raise invalid
        if action == "save_scene":
            if (fields != {"scene","material","ttl_days","enabled"} or command["enabled"] is not True
                    or command["material"] not in OPTIONS["material"]
                    or type(command["ttl_days"]) is not int or command["ttl_days"] not in (30,90,180)):
                raise invalid
        elif fields != {"scene"}:
            raise invalid
    elif action == "delete":
        if fields != {"key"} or not isinstance(command["key"], str) or command["key"] not in OPTIONS:
            raise invalid
    elif action == "set_enabled":
        if fields != {"enabled"} or type(command["enabled"]) is not bool:
            raise invalid
    elif action != "clear" or fields:
        raise invalid


def _expire_scopes(db, member, timestamp, version):
    # Lazy, additive migration under the same write lock as legacy preferences.
    # Use execute, not executescript: the latter commits an open transaction.
    db.execute("""CREATE TABLE IF NOT EXISTS shopping_memory_scopes (
        member_id INTEGER NOT NULL,
        recipient TEXT NOT NULL,
        category TEXT NOT NULL,
        scene TEXT NOT NULL,
        material TEXT, avoid_material TEXT, style TEXT,
        expires_at INTEGER NOT NULL,
        version INTEGER NOT NULL CHECK (version > 0),
        source TEXT NOT NULL CHECK (source = 'manual'),
        confirmed INTEGER NOT NULL CHECK (confirmed = 1),
        status TEXT NOT NULL CHECK (status IN ('active','revoked','expired')),
        CHECK (status = 'active' OR
               (material IS NULL AND avoid_material IS NULL AND style IS NULL)),
        PRIMARY KEY (member_id,recipient,category,scene)
    )""")
    return db.execute(
        """UPDATE shopping_memory_scopes
           SET status='expired', material=NULL, avoid_material=NULL, style=NULL, version=?
           WHERE member_id=? AND status='active' AND expires_at<=?""",
        (version, member, timestamp)).rowcount


def _write_scope(db, member, command, timestamp):
    key = (member, command["recipient"], command["category"], command["scene"])
    version = command["revision"] + 1
    if command["action"] == "delete_scope":
        db.execute(
            """UPDATE shopping_memory_scopes
               SET status='revoked', material=NULL, avoid_material=NULL, style=NULL, version=?
               WHERE member_id=? AND recipient=? AND category=? AND scene=? AND status='active'""",
            (version, *key))
        return
    # Replacement, not a patch. Omitted fields must not carry over from old records.
    attrs = [command["values"].get(k) for k in _SCOPE_VALUES]
    db.execute(
        """INSERT INTO shopping_memory_scopes
               (member_id,recipient,category,scene,material,avoid_material,style,
                expires_at,version,source,confirmed,status)
           VALUES (?,?,?,?,?,?,?,?,?,'manual',1,'active')
           ON CONFLICT(member_id,recipient,category,scene) DO UPDATE SET
               material=excluded.material, avoid_material=excluded.avoid_material,
               style=excluded.style, expires_at=excluded.expires_at,
               version=excluded.version, source='manual', confirmed=1, status='active'""",
        (*key, *attrs, timestamp + command["ttl_days"] * _DAY, version))


def _read_scopes(db, member, revision):
    result = []
    for record in db.execute(
            """SELECT recipient,category,scene,material,avoid_material,style,
                      expires_at,version,source,confirmed
               FROM shopping_memory_scopes WHERE member_id=? AND status='active'
               ORDER BY recipient,category,scene""", (member,)):
        row = dict(record)
        values = {k: row.pop(k) for k in _SCOPE_VALUES}
        values = {k: v for k, v in values.items() if v is not None}
        if (not _scope_key_valid(row) or not _scope_values_valid(values)
                or type(row["version"]) is not int or not 0 < row["version"] <= revision
                or row["confirmed"] != 1 or row["source"] != "manual"
                or type(row["expires_at"]) is not int):
            raise StoreError(_UNAVAILABLE, 503)
        result.append(dict(row, confirmed=True, values=values))
    return result


def _write(db, member, command, timestamp):
    action = command["action"]
    if action in ("save_scope", "delete_scope"):
        _write_scope(db, member, command, timestamp)
    elif action in ("save_scene", "delete_scene"):
        key = "scene:" + command["scene"]
        if action == "delete_scene":
            db.execute("DELETE FROM shopping_memory_items WHERE member_id=? AND key=?", (member,key))
        else:
            db.execute("""INSERT INTO shopping_memory_items(member_id,key,value,expires_at) VALUES(?,?,?,?)
                       ON CONFLICT(member_id,key) DO UPDATE SET value=excluded.value, expires_at=excluded.expires_at""",
                       (member,key,command["material"],timestamp+command["ttl_days"]*_DAY))
    elif action == "save":
        expiry = timestamp + command.get("ttl_days", 90) * _DAY
        db.executemany(
            """INSERT INTO shopping_memory_items(member_id,key,value,expires_at) VALUES(?,?,?,?)
               ON CONFLICT(member_id,key) DO UPDATE SET value=excluded.value, expires_at=excluded.expires_at""",
            [(member, key, value, expiry) for key, value in command["values"].items()])
    elif action == "delete":
        db.execute("DELETE FROM shopping_memory_items WHERE member_id=? AND key=?",
                   (member, command["key"]))
    elif action == "clear":
        db.execute("DELETE FROM shopping_memory_items WHERE member_id=?", (member,))
        db.execute("DELETE FROM shopping_memory_scopes WHERE member_id=?", (member,))


def _transact(store, member, command=None):
    if type(member) is not int or not 0 < member <= 2**63 - 1:
        raise StoreError("请先登录客户账户", 401)
    try:
        with store.db() as db:
            # Fetch state and perform CAS under the same lock across connections.
            db.execute("BEGIN IMMEDIATE")
            timestamp = now()
            state = db.execute("SELECT revision,enabled FROM shopping_memory_state WHERE member_id=?",
                               (member,)).fetchone()
            revision, enabled = tuple(state) if state else (0, 0)
            if type(revision) is not int or revision < 0 or enabled not in (0, 1):
                raise StoreError(_UNAVAILABLE, 503)
            expired = db.execute(
                "DELETE FROM shopping_memory_items WHERE member_id=? AND expires_at<=?",
                (member, timestamp)).rowcount
            expired += _expire_scopes(db, member, timestamp, revision + 1)
            if expired:
                revision += 1
            # A stale form must never restore expired choices. Commit the purge
            # before returning 409, including when the first access is a write.
            stale = command is not None and (expired > 0 or command["revision"] != revision)
            if command is not None and not stale:
                _write(db, member, command, timestamp)
                enabled = command.get("enabled", enabled)
                revision += 1
            if expired or (command is not None and not stale):
                db.execute(
                    """INSERT INTO shopping_memory_state(member_id,revision,enabled) VALUES(?,?,?)
                       ON CONFLICT(member_id) DO UPDATE SET revision=excluded.revision, enabled=excluded.enabled""",
                    (member, revision, enabled))
            items = [dict(row) for row in db.execute(
                "SELECT key,value,expires_at FROM shopping_memory_items WHERE member_id=? ORDER BY key",
                (member,))]
            scopes = _read_scopes(db, member, revision)
            # Validate both persisted data and the merged write before commit.
            scenes = [{"scene":row["key"][6:],"material":row["value"],"expires_at":row["expires_at"]}
                      for row in items if row["key"].startswith("scene:")]
            if any(row["scene"] not in SCENES or row["material"] not in OPTIONS["material"]
                   or type(row["expires_at"]) is not int for row in scenes):
                raise StoreError(_UNAVAILABLE,503)
            items = [row for row in items if not row["key"].startswith("scene:")]
            values = {item["key"]: item["value"] for item in items}
            if (any(type(item["expires_at"]) is not int for item in items)
                    or any(v not in OPTIONS.get(k, ()) for k, v in values.items())):
                raise StoreError(_UNAVAILABLE, 503)
            if not valid_values(values):
                raise StoreError("同一材质不能同时设为喜欢和避开", 400)
    except (sqlite3.Error, OSError, OverflowError):
        raise StoreError(_UNAVAILABLE, 503) from None
    if stale:
        raise StoreError("购物偏好已更新或过期，请刷新后重新确认", 409)
    return {"enabled": bool(enabled), "revision": revision, "items": items,
            **({"scenes":scenes} if scenes else {}),
            **({"scopes": scopes} if scopes else {}),
            "options": {key: list(options) for key, options in OPTIONS.items()}}


def snapshot(store, member) -> dict:
    """Owner management view. Check enabled before using items in a shopping task."""
    return _transact(store, member)


def change(store, member, command: dict) -> dict:
    _validate(command)
    return _transact(store, member, command)
