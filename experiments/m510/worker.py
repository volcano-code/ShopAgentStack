"""Extend the unchanged M5.9 read-only harness inside a disposable child process."""

import asyncio
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile

from shop_agent_stack import local_shop as shop, shopping_decision, semantic_selection


async def trusted(arm, text, previous, row):
    recent = [dict(name=shop.NAMES[ord(k) - 65]) for k in previous]
    d = shopping_decision.decide(text, recent, shop.NAMES, shop.CUES)
    if d.route != "model" or arm == "rules_v2":
        return list(d.targets)
    row.update(model=1, tokens=None)
    msg, usage = await shop.complete(d.cues, [], 16)
    row["tokens"] = usage["total_tokens"]
    if usage["finish_reason"] != "stop":
        raise ValueError("invalid generation")
    try:
        picks = semantic_selection.decode(msg["content"], len(shop.NAMES))
    except ValueError:
        return []
    return picks if d.accepts(picks) else []


async def execute(base, packet):
    original = base.choose

    async def choose(arm, text, previous, row):
        if arm in ("trusted", "rules_v2"):
            return await trusted(arm, text, previous, row)
        return await original(arm, text, previous, row)

    base.choose = choose
    if not shop.enabled() or packet["menu"] != shop.VERSION:
        raise ValueError("wrong demo")
    for mod in (shop, shopping_decision, semantic_selection):
        path = Path(mod.__file__)
        if sha256(path.read_bytes()).hexdigest() != packet["files"][path.name]:
            raise ValueError("stale demo")
    for job in packet["jobs"]:
        await base.run(packet["auth"], *job)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        (Path(directory) / "baseline.py").write_text(sys.argv[1])
        sys.path.insert(0, directory)
        import baseline

        asyncio.run(execute(baseline, json.load(sys.stdin)))
