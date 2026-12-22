import type { RunEvent } from "./agentTransport";

const integer = (x: unknown): x is number => Number.isSafeInteger(x) && Number(x) >= 0;
export function executionMetrics(events: RunEvent[]) {
  const receipts = events.filter(e => e.kind === "usage").map(e => e.data);
  const usage = receipts.filter(u => u.provider !== "fixture");
  const timing = events.find(e => e.kind === "state" && integer(e.data.run_ms))?.data;
  const route = events.find(e => e.kind === "status" && e.data.skill)?.data;
  const known = usage.filter(u => u.usage_known === true && integer(u.reported_tokens));
  const total = known.reduce((n,u) => n + Number(u.reported_tokens),0);
  const cost = usage.length && usage.every(u => integer(u.reference_cost_micros_cny) &&
      u.price_basis === "flash-peak-uncached-20261212")
    ? usage.reduce((n,u) => n + Number(u.reference_cost_micros_cny), 0) / 1e6 : null;
  return {
    fixtureCalls: receipts.length - usage.length,
    attempts: usage.length, unknown: usage.length - known.length,
    tokens: known.length ? total : null, cost,
    skill: route?.skill === "policy_verification" ? "售后规则核验"
      : route?.skill === "product_comparison" ? "商品对比" : null,
    duration: timing?.run_ms, first: integer(timing?.first_text_ms) ? timing.first_text_ms : null,
    trace: typeof timing?.trace_id === "string" && /^[0-9a-f]{32}$/.test(timing.trace_id) ? timing.trace_id : null
  };
}
