"""Build a self-contained presentation from the audited fresh experiment."""

import argparse
from html import escape
import json
from pathlib import Path
from .study import FRESH, ARMS, audit, success, catalog

GROUPS = dict(
    use="用途", title="品名", pair="双件", budget="预算", switch="换题", reject="拒答"
)
NAMES = dict(rule="规则", dense="向量首位", model="精排与模型", adaptive="自适应")
ROUTE = dict(
    semantic="语义", constraints="约束", model="模型", clarify="澄清", error="错误"
)


def render(folder):
    rows = [
        json.loads(line) for line in (folder / "rows.jsonl").read_text().splitlines()
    ]
    lock = json.loads((folder / "lock.json").read_text())
    report = audit(rows, lock)
    if lock["split"] != "fresh":
        raise ValueError("fresh experiment required")
    items = catalog()

    def captions(ids):
        return "、".join(escape(items[abs(n)]["name"]) for n in ids) or "无"

    charts = []
    for key, title in NAMES.items():
        arm = report["arms"][key]
        charts.append(
            f'<div class="bar {key}"><b>{title}</b><div class="track"><i style="width:{arm["passed"] / len(rows):.2%}"></i></div><strong>{arm["passed"]} / {len(rows)}</strong><span>{len(arm["wrong"])} 次不合格 · {arm["attempts"]} 次推理</span></div>'
        )
    scores = report["recall_at_5"]
    percent = [
        f"<div><small>{name}</small><strong>{scores[key]:.1%}</strong></div>"
        for key, name in (
            ("lexical", "BM25"),
            ("dense", "BGE 向量"),
            ("fused", "RRF 融合"),
            ("ranked", "精排后"),
        )
    ]
    cards = []
    for obs, (group, prev, q, label) in zip(rows, FRESH, strict=True):
        by_arm = {r["arm"]: r for r in obs["rows"]}
        auto = by_arm["adaptive"]
        ok = success(auto, label)
        verdict = "通过" if ok else "不合格发布" if auto["published"] else "未通过"
        state = "pass" if ok else "fail"
        target = (
            ("超预算 · " if label and label[0] < 0 else "") + captions(label)
            if label
            else "应拒答"
        )
        parts = [
            f'<details data-group="{group}" data-status="{state}"><summary><em>{obs["case"]:02d}　{GROUPS[group]}</em><b>{escape(q)}</b><span class="{state}">{verdict}</span></summary>',
            f"<article><p>上一轮　{captions(prev)}　 · 　目标　{target}</p>",
        ]
        for key in ARMS:
            r = by_arm[key]
            pick = (
                captions(r["published"])
                if r["published"]
                else (
                    "超预算 · " + captions(r["selected"])
                    if r["status"] == "over_budget"
                    else "未展示"
                )
            )
            mark = "✓" if success(r, label) else "×"
            tokens = r["tokens"] if r["tokens"] is not None else "未知"
            parts.append(
                f'<div class="line"><b>{mark}　{NAMES[key]}</b><span>{pick}</span><small>{ROUTE.get(r["route"], "其他")} · {tokens} token · {len(r["calls"])} 次读取</small></div>'
            )
        for n, rank in enumerate(obs["rankings"], 1):
            parts.append(f"<p>需求 {n}　精排前五　{captions(rank['ranked'])}</p>")
        parts.append("</article></details>")
        cards.append("".join(parts))
    overall = "达到全部门槛" if report["accepted"] else "仍有未达标项"
    blocks = {
        "bars": "".join(charts),
        "recall": "".join(percent),
        "cards": "".join(cards),
        "groups": "".join(
            f'<option value="{k}">{name}</option>' for k, name in GROUPS.items()
        ),
        "overall": overall,
    }
    html = Path(__file__).with_suffix(".html").read_text()
    for k, v in blocks.items():
        html = html.replace("{{" + k + "}}", v)
    return html


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.write_text(render(args.folder), encoding="utf8")
