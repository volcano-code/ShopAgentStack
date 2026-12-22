"""Host-owned rendering. Only verified fields or fixed instructions reach the user."""
from collections import Counter


def money(cents):
    return f"{cents//100}.{cents%100:02d}"


def render(result, plan):
    lines = []
    missing = result["missing"]
    orders = result["visible_orders"]
    if orders:
        lines.append("已核实本人订单 " + "、".join("#" + key[1:] for key in orders) + "。")
    if plan.policy:
        if result["sources"]:
            hit = result["sources"][0]
            lines.append(f"**申请条件**　{hit['text']} [{hit['citation_id']}]")
            lines.append("可从“我的订单”进入售后，核对订单、填写原因后查看预览。是否受理仍需业务校验和客服审核。")
        else:
            lines.append("当前没有核对到有效的申请条款，请联系人工客服核实。")
        lines.append("本轮仅查询，没有生成售后预览，也未提交申请。")
    instructions = {
        "unique_order":"请提供要核对的本人订单编号，无法仅凭“上次”确定是哪一笔。",
        "unique_item":"请注明订单里的水杯 SKU，暂时无法唯一确定原商品。",
        "item_paid_cents":"未核实这件商品的单件实付金额，请直接说明预算上限（例如“预算 80 元”）。",
        "budget_limit":"请明确预算上限，例如“预算 80 元”，或给出实付比例。",
        "capacity_ml":"原商品容量没有足够依据，暂不能比较大小。请核对原商品规格。",
        "order_unavailable":"订单暂时无法核实，请检查本人订单编号后再试。",
        "product_unavailable":"商品资料暂时无法核实，本轮不推荐。",
    }
    if "budget_limit" in missing and result["branch"]=="partial":
        instructions["budget_limit"] = "本轮剩余查询次数不足，未继续选品。请另发查询。"
    lines.extend(instructions[k] for k in missing if k in instructions)
    cap = result.get("max_price_cents")
    if cap is not None:
        prefix = ""
        if result.get("budget_basis") == "verified_item_paid_cents":
            prefix = f"单件实付 {money(result['item_paid_cents'])} 元 × {plan.ratio}%，按分向下取整。"
        details = f"按原款当前规格，容量大于 {result['capacity_gt_ml']} mL，" if result.get("capacity_gt_ml") else ""
        lines.append(f"**选购条件**　{prefix}{details}标价不超过 {money(cap)} 元。")
    elif result.get("capacity_gt_ml"):
        lines.append(f"原款当前规格 {result['capacity_gt_ml']} mL，按更大容量筛选。")
    if result["recommend"]:
        if result["applied_preferences"].get("material") and (
                result["applied_preferences"]["material"] not in result.get("material", "")):
            lines.append("本页没有同时匹配材质偏好的合适商品，以下为备选。")
        detail = [f"标价 {money(result['price_cents'])} 元"]
        if result.get("capacity"):
            detail.append(f"{result['capacity']} mL")
        if result.get("material"):
            detail.append(result["material"])
        lines.append(f"**候选**　{result['name']} [{result['recommend'][0]}]，" + "，".join(detail) +
                     "。库存以本次查询为准，结算价请在下单时核对。")
    elif result["outcome"] in ("no_match","explain_and_no_match"):
        lines.append("当前检索页没有能核实符合全部条件的商品。可调整预算、材质要求或更换品类。")
    reasons = {"original":"原商品","category":"品类不符","not_larger":"容量没有增加",
               "price_above_cap":"超出预算","out_of_stock":"无可核实的现货",
               "avoid_material":"材质含避开项或缺少标注","material":"材质不符",
               "unknown_capacity":"容量不明","unknown_price":"价格不明","stale_product":"商品资料已变化"}
    counts = Counter(result["exclude"].values())
    if counts:
        lines.append("本页排除原因包括" + "、".join(f"{reasons[k]} {n} 件" for k,n in counts.items()) + "。")
    return "\n\n".join(lines) or "当前没有可核实的结果，请补充查询条件。"
