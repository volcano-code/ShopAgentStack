"""Bounded user goals and pure read-only task transitions. No tools or IO."""

from dataclasses import asdict, dataclass, replace
from decimal import Decimal
import re
import unicodedata

from .product_constraints import COLOR_ALIASES
from .product_recall import TITLES

# A plan is allowed to name public catalogue items only. Match the entire
# clause, not a substring of an unrelated request or a generated suggestion.
_KINDS = {t.split(" ", 1)[1].replace(" ", ""): t for t in TITLES}
_ALIASES = {
    "晴雨伞": "三折晴雨伞",
    "雨具": "三折晴雨伞",
    "雨伞": "三折晴雨伞",
    "营地灯": "便携营地灯",
    "照明": "便携营地灯",
    "照明灯": "便携营地灯",
    "眼罩": "立体遮光眼罩",
    "旅行枕": "U形旅行枕",
    "鼠标": "无线鼠标",
    "键盘": "有线紧凑键盘",
    "首饰盘": "绒面首饰盘",
}
_PRICE = re.compile(
    r"(?:总)?预算(?:改为|改成|调整为|是|为|不超过)?([1-9][0-9]{0,5}(?:\.[0-9]{1,2})?|0\.\d{1,2})元"
)
_ROLE = re.compile(r"(.+?)(?:是)?(必需品?|必须|必选|可选)")
_COMMANDS = {
    "暂停任务": "pause",
    "先暂停": "pause",
    "继续任务": "resume",
    "恢复任务": "resume",
    "重新核验": "refresh",
    "重新核对": "refresh",
    "取消任务": "cancel",
    "停止任务": "cancel",
    "两件都必需": "both",
    "两件都必须": "both",
    "两件都必选": "both",
    "两件都是必需品": "both",
    "第二件可选": "optional",
    "第二件改为可选": "optional",
    "第二件改成可选": "optional",
    "只保留第一件": "first",
    "第一件颜色不限": "any_color",
}
_STEPS = (
    "search_first",
    "search_second",
    "compare",
    "read_first",
    "read_second",
    "assess",
)
_ACTIONS = frozenset((*_STEPS, "reduce", "publish", "clarify", "pause", "cancel"))
INVALID = (
    "请重新说明必需品、可选品和整单预算，例如“晴雨伞必需，营地灯可选，预算300元”。如要改为普通选购，请先发送“取消任务”。"
)


@dataclass(frozen=True)
class Command:
    kind: str
    required: tuple = ()
    optional: tuple = ()
    color: str = ""
    budget: int = 0


def _money(m):
    value = int(Decimal(m[1]) * 100)
    if not 0 < value < 100_000_000:
        raise ValueError(INVALID)
    return value


def parse(text: str, *, active=True):
    """None delegates ordinary local shopping; malformed plan commands fail closed."""
    q = "".join(unicodedata.normalize("NFKC", text).split()).rstrip("。！!")
    if q in _COMMANDS:
        return Command(_COMMANDS[q])
    if active and (m := _PRICE.fullmatch(q)):
        return Command("budget", budget=_money(m))
    if active and q.startswith("第一件改为"):
        color = COLOR_ALIASES.get(q.removeprefix("第一件改为"))
        if not color:
            raise ValueError(INVALID)
        return Command("color", color=color)
    if not re.search(r"必需|必选|可选|必须[,，]|选购任务", q):
        if active:
            raise ValueError(INVALID)
        return None
    if len(q) > 160:
        raise ValueError(INVALID)
    parts = re.split("[,;、]", q.removeprefix("选购任务:"))
    if parts[0] in ("我有背包", "已有背包", "我已有背包", "背包已有"):
        parts.pop(0)
    if len(parts) != 3 or not (money := _PRICE.fullmatch(parts[-1])):
        raise ValueError(INVALID)
    names = []
    color = ""
    optional = False
    for i, part in enumerate(parts[:2]):
        m = _ROLE.fullmatch(part)
        if not m or (not i and m[2] == "可选"):
            raise ValueError(INVALID)
        kind = m[1]
        if not i and kind not in _KINDS:
            for prefix in sorted(COLOR_ALIASES, key=len, reverse=True):
                if kind.startswith(prefix):
                    kind = kind[len(prefix) :].removeprefix("的")
                    color = COLOR_ALIASES[prefix]
                    break
        title = _KINDS.get(_ALIASES.get(kind, kind))
        if not title or title in names:
            raise ValueError(INVALID)
        names.append(title)
        optional = m[2] == "可选"
    return Command(
        "start",
        tuple(names[:1] if optional else names),
        tuple(names[1:] if optional else ()),
        color,
        _money(money),
    )


@dataclass(frozen=True)
class TaskState:
    task_id: str
    version: int
    goal_version: int
    required: tuple[str, ...]
    optional: tuple[str, ...]
    color: str
    budget: int
    strategy: str
    facts: tuple[str, ...] = ()
    todo: tuple[str, ...] = ()
    completed: tuple[str, ...] = ()
    cursor: int = 0
    replans: int = 0
    status: str = "ready"
    step: int = 1

    def __post_init__(self):
        names = self.required + self.optional
        if (
            not isinstance(self.task_id, str)
            or not self.task_id
            or len(self.task_id) > 64
            or any(
                type(v) is not int
                for v in (
                    self.version,
                    self.goal_version,
                    self.step,
                    self.cursor,
                    self.replans,
                    self.budget,
                )
            )
            or not 1 <= self.goal_version <= self.step <= self.version
            or not 0 < self.budget < 100_000_000
            or self.strategy not in ("fixed", "dynamic")
            or self.status not in ("ready", "waiting", "cancelled", "clarify")
            or not 0 <= self.replans <= 2
            or not self.required
            or len(self.optional) > 1
            or len(names) > 2
            or len(set(names)) != len(names)
            or any(n not in TITLES for n in names)
            or self.color not in ("", *COLOR_ALIASES.values())
            or len(self.facts) > 2
            or any(not re.fullmatch("[0-9a-f]{64}", v) for v in self.facts)
            or self.cursor != len(self.completed)
            or self.cursor + len(self.todo) > 10
            or not set(self.todo + self.completed) <= _ACTIONS
            or len(set(self.todo + self.completed)) != len(self.todo + self.completed)
        ):
            raise ValueError(INVALID)

    def dump(self):
        return {
            key: list(v) if isinstance(v, tuple) else v
            for key, v in asdict(self).items()
        }

    @classmethod
    def load(cls, obj):
        try:
            if set(obj) != set(cls.__dataclass_fields__):
                raise ValueError(INVALID)
            args = dict(obj)
            for k in ("required", "optional", "facts", "todo", "completed"):
                if not isinstance(args[k], list):
                    raise ValueError(INVALID)
                args[k] = tuple(args[k])
            return cls(**args)
        except (TypeError, KeyError) as exc:
            raise ValueError(INVALID) from exc


def change(old, command, rid, strategy):
    """Only an explicit customer command can modify the objective."""
    ver = old.version + 1 if old else 1
    if command.kind == "start":
        return TaskState(
            rid,
            ver,
            1,
            command.required,
            command.optional,
            command.color,
            command.budget,
            strategy,
        )
    if not old or old.status == "cancelled" or old.strategy != strategy:
        raise ValueError(INVALID)
    state = replace(
        old, version=ver, step=old.step + 1, todo=(), completed=(), cursor=0
    )
    if command.kind == "cancel":
        return replace(state, status="cancelled", facts=())
    if command.kind == "pause":
        return replace(state, status="waiting")
    if state.status == "waiting" and command.kind != "resume":
        raise ValueError("任务已暂停。请先发送“继续任务”或“取消任务”。")
    state = replace(state, status="ready")
    if command.kind in ("resume", "refresh"):
        return state
    both = state.required + state.optional
    updates = {
        "budget": dict(budget=command.budget),
        "both": dict(required=both, optional=()),
        "first": dict(required=both[:1], optional=()),
        "optional": dict(required=both[:1], optional=both[1:]),
        "color": dict(color=command.color),
        "any_color": dict(color=""),
    }
    if command.kind not in updates or (
        command.kind in ("both", "optional") and len(both) != 2
    ):
        raise ValueError(INVALID)
    revised = replace(state, **updates[command.kind])
    if revised == state:
        return state
    return replace(revised, goal_version=state.goal_version + 1, replans=0, facts=())


@dataclass(frozen=True)
class TaskEvent:
    action: str
    outcome: str = ""
    facts: tuple[str, ...] = ()


@dataclass(frozen=True)
class PlanDecision:
    state: TaskState
    action: str


def next_step(state: TaskState, event: TaskEvent) -> PlanDecision:
    """Advance only the registered head of the queue; no model-generated actions."""
    if event.action == "begin":
        if state.todo or state.completed or event.outcome or event.facts:
            raise ValueError(INVALID)
        if state.status != "ready":
            order = (
                {"waiting": "pause", "cancelled": "cancel", "clarify": "clarify"}[
                    state.status
                ],
            )
        elif len(state.required + state.optional) == 1:
            order = ("search_first", "read_first", "assess")
        elif state.strategy == "fixed":
            order = _STEPS
        else:
            order = (
                "search_first",
                "read_first",
                "search_second",
                "compare",
                "read_second",
                "assess",
            )
        return PlanDecision(replace(state, todo=order), order[0])
    if (
        not state.todo
        or state.todo[0] != event.action
        or event.action not in (*_STEPS, "reduce")
    ):
        raise ValueError(INVALID)
    done = state.completed + (event.action,)
    todo = state.todo[1:]
    s = replace(state, completed=done, cursor=len(done), todo=todo)
    if event.action in ("assess", "reduce"):
        if (
            event.outcome == "shed"
            and event.action == "assess"
            and s.optional
            and event.facts
        ):
            changed = event.facts != s.facts
            if changed and s.replans >= 2:
                todo = ("clarify",)
            else:
                s = replace(s, replans=s.replans + int(changed), facts=event.facts)
                todo = ("reduce",)
        elif event.outcome in ("match", "over_budget", "conflict", "unknown"):
            s = replace(s, facts=event.facts)
            todo = (
                "publish" if event.outcome in ("match", "over_budget") else "clarify",
            )
        else:
            raise ValueError(INVALID)
    elif event.outcome == "missing":
        if event.action == "search_second" and s.optional:
            todo = tuple(a for a in todo if a in ("read_first", "assess"))
        else:
            todo = ("clarify",)
    elif (
        event.outcome == "infeasible"
        and event.action == "read_first"
        and s.strategy == "dynamic"
    ):
        todo = ("assess",)
    elif event.outcome != "ok":
        raise ValueError(INVALID)
    s = replace(s, todo=todo)
    return PlanDecision(s, todo[0])
