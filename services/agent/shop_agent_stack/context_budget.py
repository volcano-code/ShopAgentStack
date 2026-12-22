"""Bound the initial prompt, including its system instructions. No model-generated summary."""
import re
from . import context, memory_scope, shopping_memory

MAX_CHARS = 12000
HISTORY_TURNS = 24
# Never retain a previous transaction, preference receipt, price or stock as a recent reply.
_VOLATILE = re.compile(r"[0-9０-９￥¥$]|价格|价钱|售价|标价|库存|有货|缺货|实付|订单|售后|退款|确认|授权|偏好|记住|密码|地址|令牌|token",re.I)


_PROFILE_TERMS = tuple(v for k in ("material", "style") for v in shopping_memory.OPTIONS[k])


def _safe_pair(text):
    return (not _VOLATILE.search(text) and memory_scope.recipient(text) == "self"
            and not any(term in text for term in _PROFILE_TERMS))


def cost(messages):
    return sum(context.estimate_tokens(m["content"]) + 4 for m in messages)


def _turns(messages):
    turns = []
    for msg in messages:
        if msg["role"] == "user":
            turns.append([msg])
        elif msg["role"] == "assistant" and turns:
            turns[-1].append(msg)
    return turns[-HISTORY_TURNS:]


def pack(messages, task, candidates, budget=6000):
    """Input: system, optional history, current user. Output: same framing, task immediately before user."""
    if (type(budget) is not int or budget <= 0 or len(messages) < 2
            or messages[0]["role"] != "system" or messages[-1]["role"] != "user"):
        raise ValueError("上下文预算或输入格式无效")
    if not shopping_memory.valid_values(candidates):
        raise ValueError("无效的购物偏好")
    # A prior projection cannot be a task fact, even if the caller reused its copy.
    task = {k:v for k,v in task.items() if k != "shopping_preferences"}
    system, current = messages[0], messages[-1]
    room = budget - cost([system])
    chars = MAX_CHARS - len(system["content"])
    try:
        required, meta = context.build([], task, current["content"], budget=chars,
                                       token_budget=room, strategy="snapshot", shopping=candidates)
    except ValueError:
        raise ValueError("本轮输入和任务状态超出上下文预算，请缩短输入") from None
    base, _ = context.build([], task, current["content"], strategy="snapshot",
                            token_budget=room, budget=chars)
    parts = {"system":cost([system]), "request":cost([current]), "task":cost(base[:1]),
             "preferences":cost(required)-cost(base), "history":0, "summary":0}
    used = sum(parts.values())
    size = MAX_CHARS-chars + meta["characters"]
    turns = _turns(messages[1:-1])
    kept = []
    if turns and len(turns[-1]) == 2:
        pair = turns[-1]
        text = "".join(m["content"] for m in pair)
        tokens = cost(pair)
        if (_safe_pair(text) and tokens <= 512 and tokens + used <= budget
                and size + len(text) <= MAX_CHARS):
            kept = turns.pop()
            parts["history"] = tokens
            used += tokens
            size += len(text)

    # Only predefined topics and their 1-based user turn positions in this window.
    sources = {}
    for index, turn in enumerate(turns,1):
        for label, pattern in context._TOPICS:
            if re.search(pattern,turn[0]["content"]):
                sources.setdefault(label,[]).append(index)
    summary = []
    if sources:
        text = context.topic_summary([t[0] for t in turns])
        entry = [{"role":"user","content":text}]
        if used+cost(entry) <= budget and size+len(text) <= MAX_CHARS:
            summary = entry
            parts["summary"] = cost(entry)
            size += len(text)
    return [system, *summary, *kept, *required], {
        "strategy":"layered", "history_messages":len(kept),
        "dropped_messages":len(messages)-2-len(kept), "topic_summary":bool(summary),
        "summary_turns":sources if summary else {}, "characters":size, "budget_characters":MAX_CHARS,
        "estimated_tokens":sum(parts.values()), "budget_tokens":budget, "parts":parts,
        "preference_omitted":meta.get("preference_omitted",False),
    }
