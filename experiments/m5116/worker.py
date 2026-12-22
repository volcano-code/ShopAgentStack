"""Side-by-side decisions in the isolated agent. Labels stay on the host."""

import asyncio
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
import unicodedata
from shop_agent_stack import (
    local_shop as shop,
    product_language,
    product_recall as pr,
    semantic_selection,
)


async def main(attempt):
    packet = json.load(sys.stdin)
    if not (shop.enabled() and pr.enabled()):
        raise ValueError("private product demo required")
    for mod in (shop, pr, product_language, semantic_selection):
        path = Path(mod.__file__)
        if sha256(path.read_bytes()).hexdigest() != packet["code"][path.name]:
            raise ValueError("old demo")
    for i, previous, q, arms in packet["jobs"]:
        text = "".join(unicodedata.normalize("NFKC", q).split())
        recent = [dict(name=pr.TITLES[k - 1]) for k in previous]
        cache = {}
        rows = []
        for arm in arms:
            legacy = arm == "legacy"
            slots, _ = pr.split(text, recent, shop.CUES, legacy=legacy)
            rankings = []
            for slot in slots:
                if slot not in cache:
                    cache[slot] = await pr.lookup(slot)
                r = cache[slot]
                pr.validate(r)
                rankings.append(
                    dict(
                        r,
                        **{
                            key: [pr.TITLES.index(n) + 1 for n in r[key]]
                            for key in ("dense", "lexical", "fused", "ranked", "joint")
                        },
                    )
                )
            result = await attempt(
                packet["auth"], "adaptive", text, recent, cache, legacy=legacy
            )
            rows.append(dict(arm=arm, rankings=rankings, result=result))
        print(json.dumps(dict(case=i, rows=rows)), flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        (Path(folder) / "harness.py").write_text(sys.argv[1])
        sys.path.insert(0, folder)
        from harness import attempt

        asyncio.run(main(attempt))
