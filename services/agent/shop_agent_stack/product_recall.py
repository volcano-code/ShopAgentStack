"""Opt-in private catalogue retrieval. No business actions and no free-form LLM input."""

import asyncio
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import unicodedata

from . import shopping_decision as rules
from . import product_language as language
from .fixture_routes import TITLES
from .semantic_selection import decode

SOCKET = "/run/shop-local/products.sock"
REVIEWED_FILE = "products-m61.sqlite"
ARMS = ("rule", "dense", "model", "adaptive")
# The private encoder receives the current, filtered need. A generative model
# sees only public names and matched vocabulary, never dialogue or prices.
FEATURES = tuple(
    "茶叶 咖啡 收纳 办公 厨房 洗菜 蔬菜 沙拉 户外 旅行 证件 护照 毛巾 插头 桌面 文具 睡觉 挂衣 防滑 玻璃 陶瓷 棉质 园艺 花草 洗漱 阅读 水果 照明 电脑 手机 运动 晾晒 画画 整理 洗衣 电线 电缆 垃圾 清洗 过滤 固定 饮水 露营 餐具 屏幕 盆栽 梳妆 擦干 拌菜 洗手 餐桌 书本 毛衣 拉伸 颈部 泡茶 绿植 装饰 衣物 文件 折叠 排水".split()
)
# Match whole reviewed terms on the screening copy only. In particular the
# verb 联系 still blocks 联系我 and 联系卡车司机, even beside a valid term.
TERM = re.compile(
    r"(?<![A-Za-z0-9_.-])(?:USB-C|TPE|HDMI|U\s*形)(?![A-Za-z0-9_.-])"
    r"|联系卡(?:片)?(?=$|[，,。;；？！?!的藏放夹插装置在])"
)
PRIVATE = re.compile(
    r"邮箱|微信|账号|身份证|银行卡|收件|联系|手机号|住址|密码|登录|快递|货到|付钱|[@:/]"
    r"|号码|(?:[零〇一二三四五六七八九幺][,，、。 .\-]*){7,}"
)
EXTRA_BLOCK = re.compile(r"[a-zA-Z\d]|总额|一套|一整套|成套|不要了又")
LINK = re.compile(
    r"并且还要|以及|还有(?!吗)|分别再|和|与|、|跟|搭配|再配|配一|再加|加上|另外|另一个|另一件|还要|再来|再选|再给|顺便|加一|\+"
)
VERSION = hashlib.sha256("\n".join(TITLES).encode()).hexdigest()[:16]


def enabled():
    return os.getenv("SHOP_AGENT_STACK_PRODUCT_RECALL") == "true"


def generation_rows(db):
    rows = db.execute(
        "SELECT name,body,digest,vec FROM docs JOIN vectors USING(name) ORDER BY name"
    ).fetchall()
    if any(
        db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] != len(rows)
        for table in ("docs", "vectors")
    ):
        raise ValueError("incomplete product index")
    version = hashlib.sha256(json.dumps(rows).encode()).hexdigest()
    return rows, version


def read_generation(path):
    # Published files are immutable. An atomic rename keeps both SELECTs on
    # the same inode even if a writer switches generations mid-request.
    try:
        with closing(
            sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
        ) as db:
            rows, version = generation_rows(db)
            if db.execute("SELECT version FROM generation").fetchall() != [(version,)]:
                raise ValueError("product index changed")
            return rows, version
    except sqlite3.Error:
        raise ValueError("invalid product index") from None


def catalogue():
    path = Path(SOCKET).with_name(REVIEWED_FILE)
    if not path.exists():
        return TITLES, VERSION
    rows, version = read_generation(path)
    return tuple(r[0] for r in rows), version


@dataclass(frozen=True)
class Slate:
    groups: tuple
    titles: tuple = TITLES

    def render(self):
        if self.titles != catalogue()[0]:
            raise ValueError("invalid slate titles")
        lines = []
        offset = 0
        for hints, indices in self.groups:
            if not 1 <= len(indices) <= 5 or any(
                type(k) is not int or not 0 <= k < len(self.titles) for k in indices
            ):
                raise ValueError("invalid slate")
            if not all(
                h in FEATURES or any(h in name for name in self.titles) for h in hints
            ):
                raise ValueError("unapproved vocabulary")
            lines.append("需求词：" + "、".join(hints))
            for k in indices:
                lines.append(chr(65 + offset) + " " + self.titles[k])
                offset += 1
        if not 1 <= len(self.groups) <= 2:
            raise ValueError("invalid groups")
        return "\n".join(lines)


async def lookup(q):
    try:
        async with asyncio.timeout(15):
            reader, writer = await asyncio.open_unix_connection(SOCKET, limit=16384)
            try:
                writer.write(json.dumps(q, ensure_ascii=False).encode() + b"\n")
                await writer.drain()
                return json.loads(await reader.readline())
            finally:
                writer.close()
                await writer.wait_closed()
    except Exception:
        raise ValueError("本机商品索引不可用，请稍后重试。") from None


def validate(row, titles=TITLES):
    size = min(5, len(titles))
    if not re.fullmatch("[a-f0-9]{64}", row.get("version", "")):
        raise ValueError("missing index version")
    for field in ("dense", "ranked", "lexical", "fused"):
        names = row[field]
        if (
            not isinstance(names, list)
            or len(names) != len(set(names))
            or (len(names) > size if field == "lexical" else len(names) != size)
            or any(n not in titles for n in names)
        ):
            raise ValueError("invalid candidates")
    for field in ("cosine", "scores"):
        values = row[field]
        if (
            len(values) != size
            or any(
                type(v) not in (int, float)
                or not math.isfinite(v)
                or not (-1 if field == "cosine" else 0) <= v <= 1
                for v in values
            )
            or values != sorted(values, reverse=True)
        ):
            raise ValueError("invalid scores")


def safe_terms(text, clean):
    # Constraint removal must never manufacture a term (HD30元MI).
    return (
        not PRIVATE.search(TERM.sub("", text))
        and not PRIVATE.search(TERM.sub("", clean))
        and Counter(TERM.findall(clean)) <= Counter(TERM.findall(text))
    )


def split(text, recent, cues, *, legacy=False, titles=TITLES):
    text = unicodedata.normalize("NFKC", text)
    if len(text) > 160 or rules.BLOCK.search(text):
        return [], set()
    text = text.replace("不要超过", "不超过").replace("不能超过", "不超过")
    money = rules.MONEY.findall(text)
    if (
        "超过" in text.replace("不超过", "")
        or len(money) > 1
        or (not money and re.search("预算|上限|限价", text))
    ):
        return [], set()
    clean = rules.MONEY.sub("", text)
    if not safe_terms(text, clean) or EXTRA_BLOCK.search(TERM.sub("", clean)):
        return [], set()
    if language.UNSUPPORTED.search(clean) or (
        re.search(r"HDMI|扩展坞|视频输出|显示器", clean)
        and language.VIDEO_CONFLICT.search(clean)
    ):
        return [], set()
    if rules.SINGLE.fullmatch(text):
        if len(recent) == 1 and recent[0]["name"] in titles:
            return [recent[0]["name"]], set()
        return [], set()
    excluded = set()
    if rules.NEG.search(clean) or rules.SWITCH.search(clean):
        parts = rules.SWITCH.split(clean)
        if len(parts) == 1:
            parts = re.split(r"[,。;]", clean, maxsplit=1)
        if (
            len(parts) != 2
            or rules.NEG.search(parts[1])
            or (money and text.index(money[0]) < len(parts[0]))
        ):
            return [], set()
        before, clean = parts
        excluded.update(direct(before, cues, titles, excluding=True))
        if not excluded:
            excluded.update(
                titles.index(p["name"]) for p in recent if p["name"] in titles
            )
    if legacy:
        slots = [part.strip(",。;?！!") for part in LINK.split(clean)]
    else:
        slots = language.segment(clean, lambda part: direct(part, cues, titles))
    if (
        len(slots) > 2
        or not all(slots)
        or (legacy and rules.DUAL.search(clean) and len(slots) != 2)
        or (
            len(slots) == 2
            and money
            and not re.search("每[件款个样]|单[件个价]|各自", clean)
        )
    ):
        return [], set()
    if any(
        "HDMI" in part and re.search(r"数据线|转接线|高清线", part) for part in slots
    ):
        return [], set()
    return slots, excluded


def hints(q, titles=TITLES):
    terms = [w for w in FEATURES if w in q]
    terms.extend(
        q[i : i + 2]
        for i in range(len(q) - 1)
        if any(q[i : i + 2] in t for t in titles)
    )
    return tuple(dict.fromkeys(terms))[:8]


def direct(q, cues, titles=TITLES, *, excluding=False):
    # Several products can serve these activities in the extended catalogue.
    # Keep the wording for retrieval, without inheriting a small-menu alias.
    specific = {w: kind for w, kind in cues.items() if w not in language.ACTIVITIES}
    matches, _, literal = rules.mentions(q, titles, specific)
    named = tuple(k for k in matches if k in literal and language.named(q, titles[k]))
    # A series alone can rule out a product. For multiple exclusions keep
    # every mention, even when only one uses the full catalogue name.
    if excluding and (
        not named or language.WEAK.search(q) or language.BOUNDARY.search(q)
    ):
        return matches
    return named or tuple(k for k in matches if k not in literal)


def current_catalogue(expected):
    actual = catalogue()
    if expected is not None and expected != actual:
        raise ValueError("product index changed")
    return actual


async def select(
    text,
    recent,
    cues,
    ask,
    *,
    arm="adaptive",
    lookup=lookup,
    observations=None,
    resume=None,
    legacy=False,
    catalogue=None,
    selector=None,
):
    if selector not in (None, "deterministic", "restricted") or (
        selector and arm != "adaptive"
    ):
        raise ValueError("unknown selector")
    from .product_ranking import calibrate
    from .product_choices import signal, Basket

    if arm not in ARMS:
        raise ValueError("unknown strategy")
    titles, version = current_catalogue(catalogue)
    if not titles:
        return rules.Decision()
    slots, excluded = split(text, recent, cues, legacy=legacy, titles=titles)
    if not slots:
        return rules.Decision()
    targets = [None] * len(slots)
    pending = []
    versions = set()
    ambiguous = False
    for pos, q in enumerate(slots):
        known = direct(q, cues, titles)
        if len(known) > 1 or excluded.intersection(known):
            return rules.Decision(reason="negative")
        coordinated = not legacy and bool(language.WEAK.search(q))
        if arm == "rule" or (arm == "adaptive" and known and not coordinated):
            if not known:
                return rules.Decision(reason="pair" if len(slots) > 1 else "scope")
            targets[pos] = known[0]
            continue
        row = await lookup(q)
        if version != VERSION and row.get("version") != version:
            raise ValueError("product index changed")
        validate(row, titles)
        if arm == "adaptive" and not legacy:
            row = calibrate(q, row)
        versions.add(row["version"])
        if len(versions) > 1:
            raise ValueError("product index changed")
        if observations is not None:
            observations.append(row)
        candidates = [titles.index(n) for n in row["ranked"]]
        top = candidates[0]
        dense = titles.index(row["dense"][0])
        strength = row["cosine"][0]
        first = row["scores"][0]
        second = row["scores"][1] if len(titles) > 1 else 0
        if arm == "dense":
            if strength < 0.48 or dense in excluded:
                return rules.Decision()
            targets[pos] = dense
            continue
        if coordinated:
            joint = row.get("joint", [])
            # Rejection is safer than silently handling only half the purpose.
            if (
                len(joint) != 1
                or joint[0] != titles[top]
                or top in excluded
                or (known and top not in known)
                or top != dense
                or strength < 0.47
            ):
                return rules.Decision(reason="mismatch")
            if arm == "adaptive":
                targets[pos] = top
                continue
            known = (top,)
        if top in excluded or (not known and (strength < 0.47 or first < 0.18)):
            return rules.Decision()
        confident = (first >= 0.78 and first - second >= 0.18) or (
            top == dense
            and strength >= 0.56
            and first >= 0.35
            and first - second >= 0.12
        )
        if arm == "adaptive" and confident and not selector:
            targets[pos] = top
            continue
        ambiguous |= not confident
        # Only near-ties may be reordered. Never substitute for an explicit title.
        allowed = (
            set(known)
            if known
            else {
                k
                for k, v in zip(candidates, row["scores"])
                if v >= max(0.18, first - 0.13)
            }
        )
        allowed -= excluded
        menu = tuple(k for k in candidates if k not in excluded)
        if not allowed.intersection(menu):
            return rules.Decision(reason="mismatch")
        pending.append((pos, hints(q, titles), menu, allowed))
    route = "semantic" if versions else "constraints"
    if pending and selector:
        # Only complete, authorized and non-duplicated baskets get a label.
        slots_for_choice = [
            (signal(slot), (k,)) for slot, k in zip(slots, targets, strict=True)
        ]
        for pos, _, menu, allowed in pending:
            slots_for_choice[pos] = (
                signal(slots[pos]),
                tuple(k for k in menu if k in allowed),
            )
        prompt = Basket(tuple(slots_for_choice), titles=titles)
        try:
            choices = prompt.choices()
        except ValueError:
            return rules.Decision(reason="pair")
        if (
            selector == "restricted"
            and ambiguous
            and len(choices) > 1
            and all(words or len(ids) == 1 for words, ids in slots_for_choice)
        ):
            if (
                resume
                and all(type(i) is int for i in resume)
                and tuple(resume) in choices.values()
            ):
                route, targets = "resume", tuple(resume)
            else:
                reply = await ask(prompt)
                try:
                    targets = prompt.decode(
                        reply.strip() if isinstance(reply, str) else reply
                    )
                except ValueError:
                    return rules.Decision(reason="mismatch")
                if not targets:
                    return rules.Decision()
                route = "model"
        else:
            targets = choices["A"]
    elif pending:
        slate = Slate(tuple((h, m) for _, h, m, _ in pending), titles)
        flat = [k for _, _, menu, _ in pending for k in menu]
        if (
            resume
            and len(resume) == len(targets)
            and all(type(k) is int for k in resume)
            and all(
                resume[pos] in allowed and resume[pos] in menu
                for pos, _, menu, allowed in pending
            )
        ):
            chosen = [resume[pos] for pos, _, _, _ in pending]
            route = "resume"
        else:
            response = await ask(slate)
            try:
                offsets = decode(response, len(flat))
            except ValueError:
                return rules.Decision(reason="mismatch")
            if len(offsets) != len(pending):
                return rules.Decision(reason="mismatch")
            start = 0
            for offset, (_, _, menu, _) in zip(offsets, pending):
                if not start <= offset < start + len(menu):
                    return rules.Decision(reason="mismatch")
                start += len(menu)
            chosen = [flat[i] for i in offsets]
            route = "model"
        for k, (pos, _, _, allowed) in zip(chosen, pending):
            if k not in allowed:
                return rules.Decision(reason="mismatch")
            targets[pos] = k
    if len(set(targets)) != len(slots) or excluded.intersection(targets):
        return rules.Decision(reason="pair")
    current_catalogue((titles, version))
    return rules.Decision(route, tuple(targets), reason="catalogue")
