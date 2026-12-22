"""Owner-scoped projection. The vector table contains public phrases, never account records."""
from base64 import b64decode
from functools import lru_cache
from math import sqrt
from struct import unpack

from . import memory_context, memory_scope, shopping_memory

MODES = ("none", "structured", "semantic", "combined")


@lru_cache(maxsize=64)
def _vector(name):
    from .memory_vectors import VECTORS
    raw = b64decode(VECTORS[name], validate=True)
    if len(raw) != 512:
        raise ValueError("invalid embedding size")
    values = unpack("512b", raw)
    length = sqrt(sum(x*x for x in values))
    if not length:
        raise ValueError("empty embedding")
    return tuple(x/length for x in values)


def _cosine(query, name):
    return sum(x*y for x,y in zip(_vector(query), _vector(name), strict=True))


def rank(text, keys):
    """Score public phrase IDs only. Compare all anchors before filtering to saved scenes."""
    category = memory_scope.category(text)
    cue = memory_scope.cues(text) if category else []
    query = "category_query:" + (category or "商品")
    selected = None
    if len(cue)==1 and not memory_scope.NEGATED.search(text):
        query = "cue:" + cue[0]
        scores = sorted(((_cosine(query, key), key) for key in shopping_memory.SCENES), reverse=True)
        # Weak or ambiguous contexts must not select the only scene an owner saved.
        if scores[0][0] >= .62 and scores[0][0]-scores[1][0] >= .06:
            selected = scores[0][1]
    scored = sorted(((_cosine(query,k),k) for k in keys),reverse=True)
    return selected, [key for score,key in scored if score >= .35]


def projection_cue(message):
    """A public cue only. No raw customer utterance is added to the role projection."""
    try:
        text = memory_context._normalize(message)
        cues = memory_scope.cues(text)
        if len(cues)==1 and not memory_scope.NEGATED.search(text):
            return cues[0]
    except (ImportError, OSError):
        pass
    return ""


def _project(snapshot, task, query, selected, ordering, limit, mode):
    text = "，".join(memory_context.constraints(memory_context._normalize(query), task))
    values, specific, recipient = memory_scope.merge(snapshot, text, selected, recent=bool(task.get("recent_products")))
    hits = list(dict.fromkeys(sorted(specific) + ordering))[:limit]
    # The personal profile is a separate structured record. A k-nearest cap
    # never drops explicit structured constraints. Avoidance is a hard guard.
    if mode == "semantic":
        priority = (["avoid_material"] if "avoid_material" in values else []) + hits
        selected_keys = list(dict.fromkeys(priority))[:limit]
        values = {k:v for k,v in values.items() if k in selected_keys}
    projected = {"enabled":True, "recipient":recipient, "items":[{"key":k,"value":v} for k,v in values.items()]}
    hints, meta = memory_context.resolve(projected,task,query)
    meta.update(scene_applied=bool(specific.intersection(hints)),
                recalled=sum(k in hints for k in hits))
    return hints,meta


class MemoryRecall:
    def __init__(self, store, rank=rank):
        self.store = store
        self.rank = rank

    def recall(self, member, query, limit=3, *, task=None, mode="combined"):
        if type(limit) is not int or not 1 <= limit <= 3 or mode not in MODES:
            raise ValueError("无效的记忆召回配置")
        if mode == "none":
            return {}, memory_context._meta("off")
        task = task or {}
        text = memory_context._normalize(query)
        if not memory_context._eligible(text,task):
            return {},memory_context._meta("irrelevant")
        snapshot = shopping_memory.snapshot(self.store,member)
        if not snapshot["enabled"]:
            # Preserve the shared switch semantics, without touching the vector table.
            return memory_context.resolve(snapshot,task,query)
        selected, ordering, fallback = None, [], False
        if mode != "structured" and (snapshot["items"] or snapshot.get("scenes") or snapshot.get("scopes")):
            # Only allowlisted keys enter ranking. The ranker cannot supply a material or an owner.
            ids = [r["key"]+":"+r["value"] for r in snapshot["items"]
                   if r["value"] in shopping_memory.OPTIONS.get(r["key"],())]
            try:
                signals = "，".join(memory_context.constraints(text, task))
                selected, ranked = self.rank(signals,ids)
                ordering = [k.split(":")[0] for k in ranked if k in ids]
            except (ImportError, KeyError, OSError, ValueError, TimeoutError):
                selected, fallback = None, True
            # A concurrent delete, expiry, edit or disable invalidates every prior match.
            latest = shopping_memory.snapshot(self.store,member)
            if not latest["enabled"]:
                return {},memory_context._meta("off")
            if latest["revision"] != snapshot["revision"]:
                selected,ordering,fallback = None,[],True
            snapshot = latest
        effective = "structured" if fallback else mode
        hints,meta = _project(snapshot,task,query,selected,ordering,limit,effective)
        meta.update(mode=effective, fallback=fallback)
        return hints,meta
