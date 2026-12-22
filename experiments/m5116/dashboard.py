"""Render the two verified, paired runs to one offline comparison page."""

from html import escape
import argparse
from pathlib import Path
import json
from .study import audit, suite, base


def render(folder):
    products = base.catalog()

    def show(ids):
        return "、".join(escape(products[abs(i)]["name"]) for i in ids) or "无"

    sets = {}
    for split in ("fresh", "regression"):
        d = folder / split
        rows = list(map(json.loads, (d / "rows.jsonl").read_text().splitlines()))
        report = audit(rows, json.loads((d / "lock.json").read_text()))
        stats = report["arms"]
        panels = []
        for key, title in (("legacy", "M5.11"), ("current", "M5.11.6")):
            a = stats[key]
            panels.append(f"""<section class="{key}"><h2>{title}　<span>{a["passed"]} / {len(rows)}</span></h2>
            <div class="track"><i style="width:{a["passed"] / len(rows):.2%}"></i></div>
            <div class="metrics"><p>需求数判对<strong>{a["shape_rate"]:.1%}</strong></p><p>Recall@5<strong>{a["recall"]:.1%}</strong></p><p>用途通过<strong>{a["categories"]["use"]}</strong></p><p>错误展示<strong>{len(a["wrong"])}</strong></p></div></section>""")
        cards = []
        for obs, (group, prev, q, label) in zip(rows, suite(split), strict=True):
            i = obs["case"]
            status = (
                "win"
                if i in report["wins"]
                else "loss"
                if i in report["losses"]
                else "same"
            )
            fail = i in stats["current"]["failed"]
            mark = {
                "win": "新增通过",
                "loss": "退步",
                "same": "均未通过" if fail else "均通过",
            }[status]
            goal = (
                (("超预算 · " if min(label) < 0 else "") + show(label))
                if label
                else "需澄清或拒答"
            )
            parts = [
                f'<details data-group="{group}" data-status="{status}" data-fail="{int(fail)}"><summary><span>{i:02d}</span><b>{escape(q)}</b><em class="{"fail" if fail else "ok"}">{mark}</em></summary>',
                f"<article><p>上轮商品　{show(prev)}　 · 　目标　{goal}</p>",
            ]
            by_arm = {v["arm"]: v for v in obs["rows"]}
            for key, title in (("legacy", "M5.11"), ("current", "M5.11.6")):
                record = by_arm[key]
                ranks = record["rankings"]
                r = record["result"]
                answer = (
                    show(r["published"])
                    if r["published"]
                    else (
                        "超预算 · " + show(r["selected"])
                        if r["status"] == "over_budget"
                        else "未展示"
                    )
                )
                passed = "✓" if base.success(r, label) else "×"
                parts.append(
                    f"<h3>{title}　{passed}　{answer}</h3><small>{len(ranks)} 段需求 · {r['model']} 次模型调用 · {len(r['calls'])} 次业务读取</small>"
                )
                for k, rank in enumerate(ranks, 1):
                    parts.append(f"<p>第 {k} 段前五　{show(rank['ranked'])}</p>")
            parts.append("</article></details>")
            cards.append("".join(parts))
        sets[split] = dict(
            panels="".join(panels),
            cards="".join(cards),
            text=f"新增通过 {len(report['wins'])} 题，退步 {len(report['losses'])} 题。共 {stats['current']['answerable']} 个可回答任务用于核对需求数量和召回。",
        )
    template = Path(__file__).with_suffix(".html").read_text()
    return template.replace(
        "{{DATA}}", json.dumps(sets, ensure_ascii=False).replace("<", "\\u003c")
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.write_text(render(args.evidence), encoding="utf8")
