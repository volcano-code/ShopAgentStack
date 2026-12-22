"""Optional evidence reranking on the *existing* five semantic candidates.

No IDs, evaluation labels, business facts or generation reads. The host owns
exclusions, authorization and validation before and after this transformation.
"""

import csv
import hashlib
import json
from pathlib import Path
import re

from . import product_language as language
from . import shopping_decision as rules


STAGES = ("base", "synonyms", "description", "full")

# Reviewed concepts, never product mappings. Synonyms in a family count once.
# A fit needs a feature AND an independent object in the very same document.
_FEATURES = {
    "压缩": ("抽气", "抽真空", "压扁", "抽掉空气"),
    "窄口": ("细口", "小口径"),
    "取出": ("提起", "提出来", "拿出来", "拆出来"),
    "折叠": ("折起来", "折起"),
    "遮光": ("挡光", "避光"),
    "悬挂": ("挂起", "挂上"),
}
_OBJECTS = {
    "衣物": ("外套", "衣服", "棉衣", "冬衣"),
    "干花": (),
    "枝叶": ("花枝",),
    "滤网": ("滤篮", "滤芯网"),
    "茶叶": (),
    "书本": ("书籍",),
    "围巾": (),
    "帐篷": (),
    "眼窝": ("眼睛",),
}

# Quantity and scaffolding can be rare in a small catalogue without naming
# either object. Mask in place so no new bigram is created across the gap.
_GENERIC = re.compile(r"(?:同)?一[件款个种只]|工具|物件|东西|表面|用品|用具|需要|同一")

# An explicit head or container is a veto only. A word in a description
# (including an accessory that is expressly excluded) cannot supply the head.
_HEAD = re.compile(
    r"([器机泵仪车枪箱盒袋壶杯瓶罐盆剪刀刷架筒板帘镜])(?:子)?(?=$|[，。？！,!?;；的有吗一两放给用摆买拿收带装到])"
)
_CONTAINER = re.compile(r"([杯壶碗瓶盒袋箱筒])(?:口|里|内|中|边|上|底|身)")


def _documents(version):
    """Reconstruct the public seed body and compare the *whole* index digest."""
    path = Path("/app/catalog/products.tsv")
    if not path.is_file():
        source = Path(__file__).resolve()
        if len(source.parents) < 4:
            return {}
        path = source.parents[3] / "catalog/products.tsv"
    fields = ("name", "category", "description", "material", "specification")
    try:
        with path.open(encoding="utf-8") as stream:
            rows = list(csv.DictReader(stream, delimiter="|"))
        docs = {r["name"]: " ".join(r[k] for k in fields) for r in rows}
    except (OSError, csv.Error, KeyError, TypeError, UnicodeError):
        return {}
    digest = hashlib.sha256(json.dumps(docs, sort_keys=True).encode()).hexdigest()
    return docs if len(rows) == len(docs) and digest == version else {}


def _matches(query, vocabulary):
    return {
        word
        for word, aliases in vocabulary.items()
        if word in query or any(alias in query for alias in aliases)
    }


def calibrate(query: str, row: dict, *, stage="full") -> dict:
    """Apply cumulative ablations. Preserve the upstream row for replay."""
    if stage not in STAGES:
        raise ValueError("unknown product reranking stage")
    if stage == "base" or rules.NEG.search(query) or rules.SWITCH.search(query):
        return row
    detailed = stage in ("description", "full")
    if language.WEAK.search(query):
        existing = row.get("joint", [])
        if (
            not isinstance(existing, list)
            or any(name not in row["ranked"] for name in existing)
            or len(existing) != len(set(existing))
        ):
            raise ValueError("invalid joint evidence")
        if not detailed or not existing:
            return row
        docs = _documents(row["version"])
        if not docs or not set(row["ranked"]) <= docs.keys():
            return row
        # Narrow existing evidence only. No new authorization from a synonym.
        joint = language.joint_evidence(_GENERIC.sub(" ", query), docs, existing)
        return dict(row, joint=joint)

    if language.UNSUPPORTED.search(query):
        return row
    features = _matches(query, _FEATURES)
    objects = _matches(query, _OBJECTS)
    if not features or not objects or re.search(r"不|禁止|避免|切勿|别再", query):
        return row
    # A foldable carrier and folding its contents are different requests.
    # Do not promote an incidental use in the catalogue as a required feature.
    if (
        "取出" in features
        and "滤网" not in objects
        or "悬挂" in features
        and "帐篷" in objects
        and not re.search("灯|照明", query)
        or "折叠" in features
        and (
            not re.search("可折|能折|折叠式|折叠[架篮凳袋垫]|折起来的", query)
            or re.search(r"折叠(?:衣物|衣服|外套|棉衣|冬衣|书本|书籍|围巾)", query)
        )
        or re.search(r"[泵机枪仪器](?:一|给|用于|用来|放在)", query)
    ):
        return row
    docs = _documents(row["version"])
    ranked = row["ranked"]
    if not docs or not set(ranked) <= docs.keys():
        return row
    dense = row["dense"][0]
    strength = row["cosine"][0]
    first = row["scores"][0]
    # Reuse the host's dense confidence bar. Don't change an already accepted
    # top agreement or infer support for an item absent from the five hits.
    if strength < 0.56 or dense not in ranked or (dense == ranked[0] and first >= 0.18):
        return row

    heads = _HEAD.findall(query) + _CONTAINER.findall(query)
    if any(head not in dense for head in heads):
        return row

    def support(text):
        return int(all(w in text for w in features)) + int(
            all(w in text for w in objects)
        )

    evidence = {n: support(body if detailed else n) for n, body in docs.items()}
    if [n for n, count in evidence.items() if count == 2] != [dense]:
        return row

    scores = dict(zip(ranked, row["scores"], strict=True))
    # To overturn a viable cross-encoder winner require agreement of all
    # independent lists. A weak slate can also be rescued by a unique title
    # match even if the original unexpanded lexical query missed that title.
    agreement = row["fused"][0] == dense and row["lexical"][:1] == [dense]
    if first >= 0.18:
        if not agreement or scores[dense] < 0.18:
            return row
    elif not agreement and support(dense) != 2:
        return row

    # Evidence reranking never increases a score. Calibration is separately
    # ablatable and only affects an otherwise sub-threshold supported hit.
    for name in ranked:
        scores[name] *= evidence[name] / 2
    if stage == "full" and first < 0.18:
        scores[dense] = (scores[dense] + strength) / 2
    order = sorted(ranked, key=scores.get, reverse=True)
    return dict(row, ranked=order, scores=[scores[n] for n in order])
