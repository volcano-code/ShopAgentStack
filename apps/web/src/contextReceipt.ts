export function contextReceipt(data: Record<string,unknown>): string {
  const {strategy,estimated_tokens: used,budget_tokens: budget,shopping_memory: memory} = data;
  if(strategy !== "layered" || typeof used !== "number" || typeof budget !== "number" ||
    !Number.isSafeInteger(used) || !Number.isSafeInteger(budget) || used < 0 || budget < 1 || used > budget) return "";
  const flags = memory && typeof memory === "object" ? memory as Record<string,unknown> : {};
  return [
    `初始上下文约 ${used.toLocaleString("zh-CN")} / ${budget.toLocaleString("zh-CN")} tokens`,
    data.topic_summary === true && "已提取早期话题摘要",
    flags.fallback === true ? "已回退到结构化偏好" : flags.scene_applied === true && "已参考水杯场景",
  ].filter(Boolean).join(" · ");
}
