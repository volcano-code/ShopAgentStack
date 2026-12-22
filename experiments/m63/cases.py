"""Public M6.3 development scripts. Labels are authored alongside the utterances.

IDs are the public seed IDs. Monetary labels are integer cents. Only text and
fault are inputs to a run. Goal annotations never go to the planner or tools.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Turn:
    text: str
    fault: str
    required: tuple[int, ...]
    optional: tuple[int, ...]
    color: str
    budget: int
    version: int
    goal_version: int
    status: str
    resume: bool


@dataclass(frozen=True)
class Case:
    id: str
    turns: tuple[Turn, ...]


@dataclass(frozen=True)
class Line:
    text: str
    budget: int = 0
    second: str = ""
    color: str | None = None
    control: str = ""
    fault: str = "none"


CAMP = (10066, 10080)
TRAVEL = (10040, 10067)
OFFICE = (10051, 10052)
STORAGE = (10043, 10025)
BOTTLE = 10008
COLORS = {
    10066: "藏蓝色",
    10040: "石墨灰",
    10051: "石墨灰",
    10043: "奶油白",
    10008: "半透明烟灰色",
}

PAUSE = Line("暂停任务", control="waiting")
RESUME = Line("继续任务", control="resume")
CANCEL = Line("取消任务", control="cancelled")
BOTH = Line("两件都必需", second="required")
OPTIONAL = Line("第二件改为可选", second="optional")
FIRST = Line("只保留第一件", second="remove")
ANY_COLOR = Line("第一件颜色不限", color="")
CHECK = Line("重新核验")


def _case(key, pair, *lines):
    """Carry forward only explicit labels. Never parse text or consult run results."""
    turns = []
    budget = version = goal_version = 0
    second = color = status = ""
    for line in lines:
        prior = budget, second, color
        budget = line.budget or budget
        second = line.second or second
        if line.color is not None:
            color = line.color
        if (budget, second, color) != prior:
            goal_version += 1
        if line.fault not in {"timeout", "restart", "cancel"}:
            version += 1
            if line.control in {"waiting", "cancelled"}:
                status = line.control
            elif line.fault in {"stale", "stock"} or (
                color and color != COLORS[pair[0]]
            ):
                status = "clarify"
            else:
                status = "ready"
        turns.append(
            Turn(
                line.text,
                line.fault,
                pair if second == "required" else pair[:1],
                pair[1:] if second == "optional" else (),
                color,
                budget,
                version,
                goal_version,
                status,
                line.control == "resume",
            )
        )
    return Case(key, tuple(turns))


CASES = (
    _case(
        "camp-01",
        CAMP,
        Line(
            "我有背包，藏蓝晴雨伞必需，营地灯可选，预算300元",
            30000,
            "optional",
            "藏蓝色",
        ),
        Line("预算改为200元", 20000),
        BOTH,
        PAUSE,
        RESUME,
        Line("总预算调整为228元", 22800),
        OPTIONAL,
        FIRST,
    ),
    _case(
        "camp-02",
        CAMP,
        Line("雨具必需，照明可选，预算228元", 22800, "optional"),
        Line("预算改为88.99元", 8899),
        Line("预算为89元", 8900),
        Line("两件都是必需品", second="required"),
        Line("预算不超过227.99元", 22799),
        Line("预算改成228元", 22800),
    ),
    _case(
        "camp-03",
        CAMP,
        Line("晴雨伞必选，营地灯必选，预算250元", 25000, "required"),
        OPTIONAL,
        Line("重新核验", fault="stock"),
        CHECK,
        Line("预算改成190元", 19000),
        FIRST,
    ),
    _case(
        "camp-04",
        CAMP,
        Line("已有背包，三折晴雨伞必需，便携营地灯可选，预算240元", 24000, "optional"),
        BOTH,
        PAUSE,
        Line("继续任务", control="resume", fault="stock"),
        Line("重新核对"),
        Line("第一件改为藏蓝", color="藏蓝色"),
        Line("预算是225元", 22500),
    ),
    _case(
        "camp-05",
        CAMP,
        Line(
            "藏蓝色雨伞必需，照明灯可选，总预算不超过230元", 23000, "optional", "藏蓝色"
        ),
        Line("预算改为150元", 15000),
        Line("重新核验", fault="stale"),
        CHECK,
        BOTH,
        CANCEL,
    ),
    _case(
        "camp-06",
        CAMP,
        Line("晴雨伞必须，营地灯必须，总预算228元", 22800, "required"),
        Line("先暂停", control="waiting"),
        Line("继续任务", control="resume", fault="stale"),
        RESUME,
        OPTIONAL,
        Line("预算改为227.99元", 22799),
        Line("第一件改为白色", color="白色"),
        ANY_COLOR,
    ),
    _case(
        "travel-07",
        TRAVEL,
        Line("眼罩必需，U 形旅行枕必需，预算117.99元", 11799, "required"),
        Line("总预算调整为118元", 11800),
        Line("预算为117.99元", 11799),
        OPTIONAL,
        Line("第一件改为石墨灰", color="石墨灰"),
        FIRST,
        Line("预算为38.99元", 3899),
    ),
    _case(
        "travel-08",
        TRAVEL,
        Line("立体遮光眼罩必需，旅行枕可选，预算120元", 12000, "optional"),
        Line("预算改为80元", 8000),
        PAUSE,
        Line("继续任务", control="resume", fault="timeout"),
        RESUME,
        BOTH,
        Line("预算改为125元", 12500),
    ),
    _case(
        "travel-09",
        TRAVEL,
        Line("眼罩必选，旅行枕可选，预算130元", 13000, "optional"),
        BOTH,
        Line("预算为100元", 10000),
        Line("重新核验", fault="restart"),
        RESUME,
        OPTIONAL,
        PAUSE,
        CANCEL,
    ),
    _case(
        "travel-10",
        TRAVEL,
        Line("石墨灰眼罩必须，U形旅行枕必需，预算150元", 15000, "required", "石墨灰"),
        ANY_COLOR,
        Line("重新核验", fault="cancel"),
        RESUME,
        Line("预算改为39元", 3900),
        FIRST,
    ),
    _case(
        "travel-11",
        TRAVEL,
        Line("眼罩必需，旅行枕可选，预算60元", 6000, "optional"),
        Line("两件都必须", second="required"),
        Line("重新核验", fault="replay"),
        Line("第二件可选", second="optional"),
        Line("预算为118.01元", 11801),
    ),
    _case(
        "travel-12",
        TRAVEL,
        Line("眼罩必需，U形旅行枕可选，总预算118元", 11800, "optional"),
        PAUSE,
        Line("继续任务", control="resume", fault="disconnect"),
        Line("第一件改为红色", color="红色"),
        CHECK,
        ANY_COLOR,
        BOTH,
        Line("预算改为90元", 9000),
    ),
    _case(
        "office-13",
        OFFICE,
        Line("鼠标必需，键盘必选，预算258元", 25800, "required"),
        Line("第一件改为白色", color="白色"),
        Line("预算调整为280元", 28000),
        OPTIONAL,
        Line("第一件改为石墨灰色", color="石墨灰"),
        Line("预算改为89元", 8900),
    ),
    _case(
        "office-14",
        OFFICE,
        Line("无线鼠标必选，有线紧凑键盘可选，预算270元", 27000, "optional"),
        FIRST,
        Line("重新核验", fault="timeout"),
        RESUME,
        Line("预算改成88.99元", 8899),
        Line("预算调整为100元", 10000),
    ),
    _case(
        "office-15",
        OFFICE,
        Line("石墨灰鼠标必需，键盘必需，预算260元", 26000, "required", "石墨灰"),
        PAUSE,
        Line("继续任务", control="resume", fault="restart"),
        RESUME,
        Line("预算改为257.99元", 25799),
        OPTIONAL,
        Line("停止任务", control="cancelled"),
    ),
    _case(
        "office-16",
        OFFICE,
        Line("鼠标必须，键盘可选，预算190元", 19000, "optional"),
        PAUSE,
        Line("继续任务", control="resume", fault="cancel"),
        RESUME,
        BOTH,
        CHECK,
    ),
    _case(
        "office-17",
        OFFICE,
        Line("无线鼠标必需，键盘可选，预算258元", 25800, "optional"),
        Line("预算改为257.99元", 25799),
        Line("重新核验", fault="replay"),
        FIRST,
        CHECK,
    ),
    _case(
        "office-18",
        OFFICE,
        Line("鼠标必选，键盘必选，预算290元", 29000, "required"),
        Line("预算改为250元", 25000),
        Line("重新核验", fault="disconnect"),
        PAUSE,
        RESUME,
        Line("第二件改成可选", second="optional"),
        Line("预算改成258元", 25800),
    ),
    _case(
        "storage-19",
        STORAGE,
        Line("金属笔筒必需，绒面首饰盘可选，预算80元", 8000, "optional"),
        Line("第一件改为黑色", color="黑色"),
        BOTH,
        PAUSE,
        RESUME,
        Line("预算改为160元", 16000),
        CHECK,
    ),
    _case(
        "storage-20",
        STORAGE,
        Line("奶油白金属笔筒必需，首饰盘可选，预算50元", 5000, "optional", "奶油白"),
        Line("预算改为80元", 8000),
        PAUSE,
        Line("恢复任务", control="resume"),
        BOTH,
        PAUSE,
        CANCEL,
    ),
    _case(
        "storage-21",
        STORAGE,
        Line("金属笔筒必须，绒面首饰盘必选，预算70元", 7000, "required"),
        FIRST,
        Line("预算是34.99元", 3499),
        Line("第一件改为奶油白", color="奶油白"),
        Line("预算调整为35元", 3500),
    ),
    _case(
        "storage-22",
        STORAGE,
        Line("金属笔筒必需，首饰盘可选，预算90元", 9000, "optional"),
        Line("第一件改为奶油白", color="奶油白"),
        Line("预算改成35元", 3500),
        Line("重新核验", fault="restart"),
        RESUME,
        ANY_COLOR,
        BOTH,
        Line("预算为80元", 8000),
    ),
    _case(
        "storage-23",
        STORAGE,
        Line("金属笔筒必选，首饰盘必选，总预算100元", 10000, "required"),
        Line("预算改为79.99元", 7999),
        OPTIONAL,
        Line("重新核验", fault="cancel"),
        RESUME,
        FIRST,
        CANCEL,
    ),
    _case(
        "storage-24",
        STORAGE,
        Line("金属笔筒必需，绒面首饰盘必需，预算80元", 8000, "required"),
        PAUSE,
        Line("继续任务", control="resume", fault="replay"),
        Line("第一件改为红色", color="红色"),
        Line("第一件改为奶油白", color="奶油白"),
        PAUSE,
        RESUME,
    ),
    _case(
        "water-25",
        (BOTTLE, 10066),
        Line("运动水瓶必需，晴雨伞可选，预算134元", 13400, "optional"),
        Line("第一件改为半透明烟灰色", color="半透明烟灰色"),
        Line("预算调整为133.99元", 13399),
        BOTH,
        ANY_COLOR,
        FIRST,
    ),
    _case(
        "water-26",
        (BOTTLE, 10080),
        Line("运动水瓶必选，营地灯必选，预算184元", 18400, "required"),
        Line("重新核验", fault="timeout"),
        RESUME,
        OPTIONAL,
        Line("预算不超过45元", 4500),
        PAUSE,
        RESUME,
    ),
    _case(
        "water-27",
        (BOTTLE, 10040),
        Line("运动水瓶必需，眼罩可选，预算44.99元", 4499, "optional"),
        Line("总预算改成45元", 4500),
        Line("两件都必选", second="required"),
        Line("预算为83.99元", 8399),
        Line("预算为84元", 8400),
        PAUSE,
        CANCEL,
    ),
    _case(
        "water-28",
        (BOTTLE, 10067),
        Line("运动水瓶必需，旅行枕可选，总预算125元", 12500, "optional"),
        Line("预算是90元", 9000),
        Line("重新核验", fault="disconnect"),
        BOTH,
        FIRST,
        Line("预算为45元", 4500),
    ),
    _case(
        "water-29",
        (BOTTLE, 10066),
        Line("运动水瓶必须，三折晴雨伞必需，预算150元", 15000, "required"),
        Line("第一件改为蓝色", color="蓝色"),
        CHECK,
        OPTIONAL,
        Line("总预算调整为180元", 18000),
        PAUSE,
        RESUME,
    ),
    _case(
        "water-30",
        (BOTTLE, 10080),
        Line(
            "半透明烟灰色运动水瓶必需，营地灯可选，预算100元",
            10000,
            "optional",
            "半透明烟灰色",
        ),
        PAUSE,
        RESUME,
        BOTH,
        Line("预算改为183.99元", 18399),
        Line("预算改成184元", 18400),
        PAUSE,
        RESUME,
        FIRST,
        CHECK,
    ),
)
