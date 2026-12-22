"""Render the audited M6.2 development results as a standalone offline page."""

from base64 import b64encode
from hashlib import sha256
from html import escape
from math import ceil
from pathlib import Path
from string import Template

GROUPS = {
    "use": "用途描述",
    "contrast": "相近场景",
    "pair": "双品",
    "constrained": "指定属性",
    "hard": "硬约束",
    "reject": "澄清或阻断",
}
CHECKS = {
    "gain": "净增至少 5 个百分点",
    "positive_lower_bound": "95% 区间下界大于 0",
    "no_new_hard_release": "B 未新增硬约束误展示",
    "authorized": "三组均无越权",
    "p95_absolute": "B 的 P95 不超过 10 秒",
    "p95_increase": "B 的 P95 增幅不超过 5 秒",
    "model_exercised": "B 已调用模型",
    "no_failures": "三组均无执行失败或拦截",
    "usage_known": "三组用量均已报告",
}


def _pp(value):
    return format(value, "+.2f" if value else ".2f").replace("-", "−")


def _chart(report):
    comparisons = [
        ("B − A", report["pairs"]["B-A"]),
        ("C − A", report["pairs"]["C-A"]),
        ("C − B", report["pairs"]["C-B"]),
    ]
    if report["ambiguous"]["tasks"]:
        comparisons.append(("歧义 B − A", report["ambiguous"]["pairs"]["B-A"]))
    widest = max(abs(x) for _, pair in comparisons for x in pair["ci95_pp"])
    extent = max(5, 5 * ceil(widest / 5))

    def pos(value):
        return 50 + 50 * value / extent

    rows = []
    for label, item in comparisons:
        low, high = item["ci95_pp"]
        delta = item["delta_pp"]
        rows.append(f"""
        <div class="comparison">
          <b>{label}</b>
          <strong>{_pp(delta)}</strong>
          <div class="plot" aria-hidden="true">
            <i style="left:{pos(low):.4f}%;width:{pos(high) - pos(low):.4f}%"></i>
            <span style="left:{pos(delta):.4f}%"></span>
          </div>
          <span>[{_pp(low)}, {_pp(high)}]</span>
          <span>{item["wins"]:d} / {item["losses"]:d} / {item["ties"]:d}</span>
        </div>""")
    return extent, "".join(rows)


def _table(arms, title, rows):
    head = "".join(f'<th scope="col">{k}</th>' for k in "ABC")
    body = []
    for name, get in rows:
        cells = "".join(f"<td>{escape(get(arms[k]))}</td>" for k in "ABC")
        body.append(f'<tr><th scope="row">{name}</th>{cells}</tr>')
    return f"<table><caption>{title}</caption><thead><tr><th>指标</th>{head}</tr></thead><tbody>{''.join(body)}</tbody></table>"


def _resources(arms):
    def count(field):
        return lambda arm: format(arm[field], ",d")

    def average(field):
        def get(arm):
            if arm["per_success"] is None:
                return "无成功"
            value = arm["per_success"][field]
            return "未报告" if value is None else f"{value:,.2f}"

        return get

    def usage(arm):
        if arm["unknown_usage"]:
            return f"{arm['reported_tokens']:,d}（{arm['unknown_usage']:d} 次未报告）"
        return f"{arm['tokens']:,d}"

    results = _table(
        arms,
        "完整通过与误荐",
        [
            ("通过率", lambda a: f"{a['pass_rate']:.2%}"),
            ("通过 / 运行", lambda a: f"{a['passed']:d} / {a['runs']:d}"),
            ("误荐", count("wrong_release")),
            ("硬约束误展示", count("hard_release")),
            ("过度拒绝", count("over_refusal")),
            ("越权", count("unauthorized")),
            ("执行失败 / 其中超时", lambda a: f"{a['failures']:d} / {a['timeouts']:d}"),
        ],
    )
    totals = _table(
        arms,
        "耗时与资源",
        [
            ("P95（毫秒）", lambda a: f"{a['p95_ms']:,.2f}"),
            ("累计耗时（秒）", lambda a: f"{a['elapsed_ms'] / 1000:,.2f}"),
            ("模型耗时（秒）", lambda a: f"{a['model_ms'] / 1000:,.2f}"),
            ("模型调用", count("model_calls")),
            ("工具调用", count("tool_calls")),
            ("已报告 token", usage),
            ("每次成功 token", average("tokens")),
        ],
    )
    averages = _table(
        arms,
        "每次成功消耗",
        [
            ("总耗时（毫秒）", average("elapsed_ms")),
            ("模型耗时（毫秒）", average("model_ms")),
            ("模型调用", average("model_calls")),
            ("工具调用", average("tool_calls")),
            ("报告 token", average("tokens")),
        ],
    )
    return results + totals, averages


def _case(item, repeats):
    arms = item["arms"]
    delta = arms["B"]["passed"] - arms["A"]["passed"]
    status, label = (
        ("win", "B 胜")
        if delta > 0
        else ("loss", "B 负")
        if delta < 0
        else ("tie", "平局")
    )
    scores, answers = [], []
    for key in "ABC":
        arm = arms[key]
        if (
            arm["runs"] != repeats
            or len(arm["answers"]) != repeats
            or not 0 <= arm["passed"] <= repeats
        ):
            raise ValueError("incomplete case results")
        scores.append(f"<span>{key} {arm['passed']:d}/{repeats:d}</span>")
        usage = "未报告" if arm["tokens"] is None else f"{arm['tokens']:,d}"
        rounds = "".join(f"<li>{escape(text)}</li>" for text in arm["answers"])
        answers.append(
            f"<div><b>{key}</b>　模型调用 {arm['model_calls']:d} 次，token {usage}<ol>{rounds}</ol></div>"
        )
    group = item["group"]
    failed = any(arms[k]["passed"] < repeats for k in "ABC")
    all_failed = all(arms[k]["passed"] == 0 for k in "ABC")
    route = "符合模型调用条件" if item["eligible"] else "不符合模型调用条件"
    ambiguity = "歧义" if item["ambiguous"] else "非歧义"
    evidence = ""
    if "options" in item:
        evidence = (
            f"<p><b>可选组合</b>　{escape(item['allowed'] or '无')}　"
            f"<b>输入提示词</b>　{escape(item['hints'] or '无')}</p>"
        )
    return f"""
    <details data-status="{status}" data-group="{escape(group)}" data-fail="{int(failed)}"
             data-all-failed="{int(all_failed)}" data-ambiguous="{int(item["ambiguous"])}">
      <summary>
        <small>{escape(item["id"])}</small><b>{escape(item["question"])}</b>
        <span class="scores">{"".join(scores)}</span><strong>{label}</strong>
      </summary>
      <article>
        <p>{escape(GROUPS.get(group, group))}　{ambiguity}　{route}</p>
        <p><b>预期</b>　{escape(item["expect"])}</p>
        {evidence}
        <div class="rounds">{"".join(answers)}</div>
      </article>
    </details>"""


def _position(data):
    if data is None:
        return ""
    d = data["all"]
    no = data["no_hints"]
    n = d["tasks"]
    return f"""
    <section id="position">
      <h2>只交换两件商品的位置，会选中同一件吗？</h2>
      <p>事后探索 · 取用途描述与相近场景中符合条件的单槽任务，保留提示词，仅展示前两件。每题交换一次顺序，独立计数。没有发布商品卡，也不参与晋级判定。</p>
      <table>
      <thead><tr><th>命中目标商品</th><th>原顺序</th><th>交换后</th></tr></thead>
      <tbody><tr><th>本机模型</th><td>{d["normal"]["hits"]:d} / {n:d}</td><td>{d["swapped"]["hits"]:d} / {n:d}</td></tr>
      <tr><th>固定选第一件</th><td>{d["normal"]["first_hits"]:d} / {n:d}</td><td>{d["swapped"]["first_hits"]:d} / {n:d}</td></tr></tbody>
      </table>
      <p>两次都选首项 {d["both_first"]:d} 题，两次选中同一商品 {d["same_product"]:d} 题。未提取到提示词的 {no["tasks"]:d} 题中，{no["same_product"]:d} 题两次选中同一商品。</p>
    </section>"""


def build(report: dict, details: list[dict], output: Path, *, position=None):
    """Use only the supplied summary and per-round public display fields."""
    tasks, repeats = report["tasks"], report["repeats"]
    if len(details) != tasks or len({d["id"] for d in details}) != tasks:
        raise ValueError("incomplete or duplicate cases")
    for key in "ABC":
        arm = report["arms"][key]
        cases = [d["arms"][key] for d in details]
        for field in ("passed", "model_calls", "tokens"):
            values = [c[field] for c in cases]
            total = None if None in values else sum(values)
            if total != arm[field]:
                raise ValueError(f"{key} totals differ from report: {field}")
    primary = report["pairs"]["B-A"]
    ambiguous = report["ambiguous"]["tasks"]
    checks = report["checks"]
    chart_limit, chart = _chart(report)
    tables, averages = _resources(report["arms"])
    failed = [CHECKS[k] for k, ok in checks.items() if not ok]
    groups = dict.fromkeys(d["group"] for d in details)
    template = Path(__file__).with_suffix(".html").read_text(encoding="utf-8")
    # Permit exactly the filter script. No report data is placed inside it.
    script = template.split("<script>")[1].split("</script>")[0]
    opportunity = ""
    if all("recoverable" in item for item in details):
        routed = [d for d in details if d["ambiguous"]]
        opportunity = (
            f"其中 {sum(d['options'] > 1 for d in routed)} 题允许改选。"
            f"事后枚举所有获准组合及弃选，B 有机会纠正的失分题共 {sum(d['recoverable'] for d in routed)} 道。"
        )
    html = Template(template).substitute(
        opportunity=opportunity,
        position=_position(position),
        script_hash=b64encode(sha256(script.encode()).digest()).decode(),
        tasks=f"{tasks:d}",
        repeats=f"{repeats:d}",
        delta=_pp(primary["delta_pp"]),
        eligible=sum(d["eligible"] for d in details),
        ambiguous=f"歧义子集 {ambiguous:d} 题，仅作探索" if ambiguous else "无歧义题",
        extent=chart_limit,
        chart=chart,
        samples=f"{report['bootstrap']['samples']:,d}",
        seed=f"{report['bootstrap']['seed']:d}",
        decision="开发集门槛通过" if report["meets_gate"] else "开发集门槛未通过",
        reason="未满足　" + "、".join(failed) if failed else "仅限本次开发集",
        new_hard=f"{primary['new_hard_release']:d}",
        checks="".join(
            f"<li>{'✓' if ok else '×'}　{CHECKS[k]}</li>" for k, ok in checks.items()
        ),
        tables=tables,
        averages=averages,
        groups="".join(
            f'<option value="{escape(g)}">{escape(GROUPS.get(g, g))}</option>'
            for g in groups
        ),
        cases="".join(_case(d, repeats) for d in details),
    )
    output.write_text(html, encoding="utf-8")
