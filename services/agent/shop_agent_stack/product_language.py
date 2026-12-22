"""Conservative Chinese coordination analysis for the local product menu."""

import re

# A quantity boundary outranks conjunctions within either item.
BOUNDARY = re.compile(
    r"并且还要|分别再|另外(?:再)?(?:来|要|买|选)?|另一[个件款样]|还要|再来|再选|再给|顺便|搭配|再配|配一|再加|加上|加一|还有(?!吗)|\+"
)
WEAK = re.compile(r"以及|和|与|跟|、|又能|并且可以")
DEGREE = re.compile(
    r"比较(?=方便|好用|好拿|好洗|好看|好收|耐用|便宜|实用|容易|省|舒服|舒适|适合|合适|轻便|小巧|轻(?=的|$)|小(?=的|$)|大(?=的|$)|厚|薄|便携|结实|简|稳|安全|顺手|牢固|柔软|精致|快|划算|贵|细|灵活|清晰|高效)"
)
PLURAL = re.compile(r"两[样件款个种]|各[挑买来要选]|分别|各自|都买|都要|各一")
COMPARE = re.compile(r"对比|比较|相比|比一比|哪[款件个].{0,5}更")
ACTION = re.compile(
    r"归档|处理|整理|分类|放置|分装|收纳|记录|分隔|托住|洗|擦|清洁|过滤|盛|装|挂|搅拌|切|晾|沥|拌|摆放|书写|写|固定|保管|存放|打包|裁|绑|标记|区分|分开|夹住|冲泡|遮|清理|搬运|吸干|刷|存储|分离"
)
SHARED = re.compile(
    r"既能|既可以|同时|兼顾|同一|两用|都能|通用|都可以|一起|一个就|一件就|一款就"
)
NEW_OBJECT = re.compile(
    r"^(?:,)?(?:我想|我要|买|要|想|再|还有|求|另一|一[件个款把台双只]|(?:能|给|用来|可以).+的.*(?:器具|工具|用品|[器巾子盒架]))"
)
TRIM = ",。;?！!"
ACTIVITIES = frozenset(("记笔记", "记手账", "手写笔记"))
# Out-of-catalogue accessories/devices are not the objects they are used on.
UNSUPPORTED = re.compile(
    r"笔芯|笔杆|笔盒|笔袋|墨水替换|气泵|气筒|真空泵|充气机|加湿器|除湿机"
    r"|(?:挡光|遮光|避光).{0,8}(?:窗帘|墨镜|太阳镜|遮阳板)|(?:窗帘|墨镜|太阳镜|遮阳板).{0,8}(?:挡光|遮光|避光)"
)
VIDEO_CONFLICT = re.compile(
    r"(?:不支持|没有|无法|不提供|不带|不能|无)(?:传输|输出)?(?:视频|图像|画面)"
    r"|(?:只|仅)(?:能|可以|可|支持|供)?(?:用于|用来)?(?:充电|供电)"
    r"|视频(?:输出|传输)?(?:功能)?(?:不支持|不行|不可用|没有)"
    r"|(?:不确定|不清楚|不知道|是否).{0,6}(?:支持|视频)"
)
# A bounded event clause, independent of any material or colour exclusions.
PREVENT_EVENT = re.compile(
    r"避免(?=(?:房|室内)?门(?:自己|自动|自行|突然|意外)?(?:关上|关闭|合上)(?:$|[，,。;；？！?!]))"
)
PAIR_PREFIX = re.compile(
    r"^(分别[买选要])两件(?=[,，]一[件个款把台只].+(?:另|和|与|、)一[件个款把台只])"
)


def constraint_text(text):
    """Disambiguate only the parser copy. Keep original slot and quote text."""
    # A pair prefix followed by two independently counted items does not
    # request two units of the first product. Suffix quantities stay intact.
    text = PAIR_PREFIX.sub(r"\1", text)
    return PREVENT_EVENT.sub("防止", text)


def named(text, title):
    """Require a product head, not a series, a generic family or a part."""
    kind = title.split(" ", 1)[1]
    suffix = kind[-2:]
    if suffix == "毛巾":
        return kind in text
    if suffix == "套装":
        return kind[:-2] in text
    if kind.endswith("笔记本"):
        return bool(re.search(r"笔记本(?!电脑)", text))
    if kind.endswith(("杯", "瓶")):
        return bool(re.search(re.escape(suffix) + r"(?!(?:的)?[底口壁身])", text))
    return suffix in text


def comparison(text):
    # Keep all mentions for retrieval. Remove degree modifiers only for parsing.
    masked = DEGREE.sub("", text)
    return bool(
        COMPARE.search(masked)
        or (not DEGREE.search(text) and re.search("哪款|哪件|哪个", text))
    )


def shared(text, left, right, identify):
    if not left or not right or NEW_OBJECT.search(right):
        return False
    # Two explicitly distinct categories cannot be treated as one product.
    a, b = identify(left), identify(right)
    if a and b and set(a) != set(b):
        return False
    if a and not b and not re.search(r"用来|用于|可以|能|适合|帮我把", left):
        return False
    if SHARED.search(text):
        return True
    # Do not attach an earlier action across a punctuation boundary.
    prefix = re.split(r"[,;。]", left)[-1]
    suffix = re.split(r"[,;。]", right)[0]
    return bool(
        ACTION.search(prefix)
        or ACTION.search(suffix)
        or re.search("把|将|用来|用来放|同时|用于|能给", prefix)
    )


def segment(text, identify):
    """Return no more than two whole needs, retaining both objects of a shared use."""
    compare = comparison(text)
    plural = PLURAL.search(text)
    outer = BOUNDARY.split(text)
    if len(outer) > 2:
        return []
    groups = []
    for part in outer:
        part = part.strip(TRIM)
        pieces = [v.strip(TRIM) for v in WEAK.split(part)]
        if not all(pieces) or len(pieces) > 2:
            return []
        if len(pieces) == 1:
            groups.append(part)
            continue
        left, right = pieces
        common = shared(part, left, right, identify)
        if len(outer) == 2:
            if not common:
                return []
            groups.append(part)
        elif common and not compare and not plural:
            groups.append(part)
        elif common and re.search("两[件个款]都", part):
            return []
        else:
            groups.extend(pieces)
    if (compare or plural) and len(groups) != 2:
        return []
    return groups


def joint_evidence(q, docs, ranked):
    """A distinct low-frequency bigram from each coordinated object must co-occur."""
    parts = WEAK.split(q)
    if len(parts) != 2:
        return []

    def terms(s):
        return {
            s[i : i + 2]
            for i in range(len(s) - 1)
            if re.fullmatch("[一-鿿]{2}", s[i : i + 2])
        }

    left, right = map(terms, parts)

    def rare(words):
        return {w for w in words if 0 < sum(w in doc for doc in docs.values()) <= 4}

    a, b = rare(left - right), rare(right - left)
    return [
        n
        for n in ranked
        if any(w in docs[n] for w in a) and any(w in docs[n] for w in b)
    ]
