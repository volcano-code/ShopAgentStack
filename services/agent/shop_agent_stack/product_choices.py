"""Encode complete legal baskets. No question, prices or model-supplied IDs."""

from dataclasses import dataclass
from itertools import product
from string import ascii_uppercase

from . import product_recall as recall

# Public concepts only. Match the source, never infer a customer's attributes.
TERMS = tuple(
    dict.fromkeys(
        (
            *recall.FEATURES,
            *(
                "抽气 外套 压缩 衣物 干花 花枝 细口 窄口 滤网 提出 过滤 泡茶 茶壶 茶叶 "
                "书写 笔夹 笔尖 三支 手账 画草图 计时 称重 克 加面粉 漏掉 沥水 面条 "
                "提环 瓶口 刀叉勺 套装 拉链 靠垫 遮光 头带 键鼠 拨动 抽屉 "
                "视频输出 接口 显示器 HDMI USB-C 翻盖 联系卡 行李 小座位 跳绳 转盘 "
                "交叉 腿 盆栽 绿植 插牌 播种 日期 手柄 细网 书架 桌面 照片 横放 竖放 "
                "整理 线头 杯口 双手 两侧 把手 软垫 门牌 吸水 喷雾 擦拭 屏幕 眼镜 "
                "植物 园艺 插花 餐桌 玄关 归档 票据 纸张 门挡 抽真空 防泼溅"
            ).split(),
        )
    )
)


def signal(query):
    return tuple(w for w in TERMS if w in query)[:8]


def alternatives(groups):
    if not 1 <= len(groups) <= 2 or any(
        not 1 <= len(g) <= 5
        or len(set(g)) != len(g)
        or any(type(i) is not int or i < 0 for i in g)
        for g in groups
    ):
        raise ValueError("invalid candidate group")
    return tuple(v for v in product(*groups) if len(set(v)) == len(v))


@dataclass(frozen=True)
class Basket:
    groups: tuple
    labels: str = ""
    ordered: bool = False
    titles: tuple = recall.TITLES

    def choices(self):
        rows = alternatives(tuple(ids for _, ids in self.groups))
        keys = self.labels or ascii_uppercase[: len(rows)]
        if (
            not rows
            or len(keys) != len(rows)
            or set(keys) != set(ascii_uppercase[: len(rows)])
        ):
            raise ValueError("invalid basket keys")
        return dict(zip(keys, rows, strict=True))

    def decode(self, reply):
        if reply == "?":
            return ()
        if not isinstance(reply, str) or reply not in self.choices():
            raise ValueError("invalid basket reply")
        return self.choices()[reply]

    def render(self):
        if self.titles != recall.catalogue()[0]:
            raise ValueError("catalogue changed")
        words = []
        for hints, ids in self.groups:
            if len(hints) > 8 or any(
                h not in TERMS
                and not (len(h) == 2 and any(h in t for t in self.titles))
                for h in hints
            ):
                raise ValueError("unapproved vocabulary")
            if any(type(i) is not int or not 0 <= i < len(self.titles) for i in ids):
                raise ValueError("bad catalogue index")
            words.append("、".join(hints))
        lines = ["需求词：" + " / ".join(words)]
        lines.extend(
            k + " " + " + ".join(self.titles[i] for i in ids)
            for k, ids in self.choices().items()
        )
        return "\n".join(lines)

    def instruction(self):
        order = "候选已按相关性排序。" if self.ordered else ""
        return (
            "从下列完整方案中选出最符合所有需求的一项。"
            + order
            + "只输出该项前的大写字母。没有合适方案时只输出 ?。"
        )
