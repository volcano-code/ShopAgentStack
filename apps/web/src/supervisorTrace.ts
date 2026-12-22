import type { AgentRun, RunEvent } from "./agentTransport";

type Provider = { id: string; configured: boolean; test?: boolean };

export const strategies = { fixed: "固定流程", react: "ReAct 逐步决策", plan_execute: "先规划后执行" };
export type Strategy = keyof typeof strategies;

export function supervisorMode(provider: Provider | undefined, requested: boolean, strategy: Strategy = "fixed") {
  if (provider?.id === "local_qwen" && provider.configured && provider.test === false) {
    return { available:true, enabled:true, payload:{supervisor:true, strategy:strategy==="react"?"react":"plan_execute"} };
  }
  const available = provider?.id === "fixture" && provider.configured === true && provider.test === true;
  const enabled = available && requested === true;
  const mode = strategy === "react" || strategy === "plan_execute" ? {strategy} : {};
  return { available, enabled, payload: enabled ? { supervisor: true, ...mode } : {} };
}

const roles = {
  parent: "任务调度", order: "订单核实", policy: "政策核验", product: "商品筛选",
  candidate: "规格筛选", budget: "预算核算",
};
const phases = {
  plan: "制定计划", started: "执行中", completed: "已完成", blocked: "受阻",
  failed: "失败", retry: "重试", merged: "已汇总",
};
const basketBranches = {
  basket_single: "仅系统核验", basket_fixed: "固定分工核验", basket_on_demand: "按需分工核验",
};
const branches = {
  ...basketBranches,
  direct: "单任务直达", parallel: "并行处理", dependent: "按依赖顺序处理",
  parallel_then_dependent: "并行核对订单和政策，再筛选商品",
  clarify: "需要补充信息", partial: "部分完成", timeout: "超时", cancel: "已取消",
};
const outcomes = {
  reviewed: "核验完成",
  recommend: "推荐商品", explain_and_recommend: "说明售后流程并推荐商品",
  owned_orders_and_policy: "汇总本人订单与政策", no_match: "没有符合条件的商品",
  ask_item: "请确认具体商品", ask_budget: "请补充预算", ask_order: "请确认订单",
  ask_capacity: "请补充容量", order_only_policy_gap: "仅核实订单，政策依据不足",
  deadline_exceeded: "超过时间限制", cancelled: "已取消", partial: "部分完成",
  unavailable: "暂时无法核实", explain_and_no_match: "说明售后流程，未找到合适商品",
};
const gaps = {
  unique_item: "商品不明确", unique_order: "订单不明确", item_paid_cents: "缺少单件实付",
  capacity_ml: "缺少容量", effective_policy: "缺少有效政策依据", order_unavailable: "订单暂不可查",
  product_unavailable: "商品暂不可查", budget_limit: "执行预算不足",
  no_match: "无匹配商品", stale_product: "商品信息已变化",
};

function keyOf<T extends object>(table: T, value: unknown): value is keyof T {
  return typeof value === "string" && Object.hasOwn(table, value);
}

function knownKeys<T extends object>(table: T, values: unknown) {
  return Array.isArray(values) ? [...new Set(values.filter((v): v is keyof T => keyOf(table, v)))] : [];
}

const count = (v: unknown) => typeof v === "number" && Number.isSafeInteger(v) && v >= 0 ? v : undefined;

// Project each receipt onto local labels. Never fall back to displaying event text,
// tool arguments, branch identifiers or arbitrary child metadata.
function stepOf(event: RunEvent) {
  const { data: d } = event;
  if (event.kind !== "supervisor" || !d || !keyOf(roles, d.role) || !keyOf(phases, d.phase)) return null;
  // A basket role checks a proposal. Only the host verifies the live sources.
  const basket = keyOf(basketBranches, d.branch);
  return {
    id: event.id, role: d.role, phase: d.phase,
    name: basket && d.role === "policy" ? "政策冲突检查" : roles[d.role],
    label: basket && d.phase === "blocked" ? "建议未采用" : phases[d.phase],
    branch: keyOf(branches, d.branch) ? branches[d.branch] : null,
    outcome: keyOf(outcomes, d.outcome) ? outcomes[d.outcome] : null,
    roles: basket ? [] : knownKeys(roles, d.roles).filter(r => r !== "parent"),
    depends: basket ? [] : knownKeys(roles, d.depends_on).map(k => roles[k]),
    gaps: knownKeys(gaps, d.gaps).map(k => gaps[k]),
    elapsed: count(d.elapsed_ms), calls: count(d.tool_calls),
    searches: count(d.policy_searches), replans: count(d.replans),
  };
}

const planningStates = {
  requested: "已发起委派", working: "远端规划中", accepted: "已采用远端方案",
  fallback: "已切换到本地方案", unavailable: "未取得检索方案",
};
const planningReasons = {
  timeout: "等待超时", transport: "连接中断", identity: "服务身份不符", invalid: "响应无效",
  expired: "方案已过期", budget: "剩余预算不足", configuration: "服务配置不可用",
};

function policyDelegation(events: RunEvent[], running: boolean) {
  let receipt = null;
  for (const {kind, data} of events) {
    if (kind !== "delegation" || data?.protocol !== "a2a/1.0" || !keyOf(planningStates, data.state)) continue;
    const state = data.state;
    const pending = state === "requested" || state === "working";
    receipt = {
      state, label: pending && !running ? "未完成" : planningStates[state],
      elapsed: count(data.elapsed_ms),
      reason: (state === "fallback" || state === "unavailable") && keyOf(planningReasons, data.reason)
        ? planningReasons[data.reason] : null,
    };
    // One plan per run. A late remote response cannot supersede a local decision.
    if (!pending) break;
  }
  return receipt;
}

const actions = { order: roles.order, policy: roles.policy, product: roles.product,
  supplement: "换模板补查", abstain: "保留政策缺口" };

function decisionOf({ id, kind, data }: RunEvent) {
  if (kind !== "harness" || (data?.source !== "fixture" && data?.source !== "model") || !keyOf(strategies, data.strategy) ||
      (data.phase !== "plan" && data.phase !== "replan") || !Array.isArray(data.batches) ||
      data.batches.length < 1 || data.batches.length > 3) return [];
  const labels = [];
  for (const batch of data.batches) {
    const keys = knownKeys(actions, batch);
    if (!keys.length || keys.length > 2 || keys.length !== batch.length) return [];
    labels.push(keys.map(k => actions[k]).join(" + "));
  }
  return [{ id, model: data.source === "model", strategy: strategies[data.strategy], label: labels.join(" → "), revised: data.phase === "replan" }];
}

export function supervisorTrace(events: RunEvent[], running: boolean) {
  // Live SSE, bounded recovery and paginated history all share the same ordered
  // event IDs. Do not reconstruct a plan from the current switch or user input.
  const steps = events.map(stepOf).filter(step => step !== null);
  if (!steps.length) return null;
  const parent = steps.filter(s => s.role === "parent");
  const last = parent.at(-1);
  const lanes = (["order", "candidate", "budget", "policy", "product"] as const).flatMap(role => {
    const own = steps.filter(s => s.role === role);
    if (!own.length && !parent.some(s => s.roles.includes(role))) return [];
    const recent = own.at(-1);
    const pending = !recent || ["plan", "started", "retry"].includes(recent.phase);
    return [{
      role, name: recent?.name ?? roles[role], phase: recent?.phase,
      status: !running && pending ? "未完成" : recent?.label ?? "待执行",
      depends: own.find(s => s.depends.length)?.depends ?? [],
    }];
  });
  const decisions = events.flatMap(decisionOf);
  return { steps, lanes, last, decisions, strategy: decisions[0]?.strategy, delegation: policyDelegation(events, running), branch: parent.find(s => s.branch)?.branch };
}

export type SupervisorTrace = NonNullable<ReturnType<typeof supervisorTrace>>;

export function runSupervisorTrace(run: AgentRun, running: boolean) {
  if (run.provider === "fixture" || run.provider === "local_qwen") return supervisorTrace(run.events, running);
  // Local shopping can review merchandise only. It has no policy or planning delegation.
  if (run.provider !== "local_shop") return null;
  return supervisorTrace(run.events.filter(({kind, data}) =>
    kind === "supervisor" && keyOf(basketBranches, data?.branch) &&
    (data.role === "parent" || data.role === "candidate" || data.role === "budget")), running);
}

export function shoppingLabel(events: RunEvent[]) {
  const event = events.find(e => e.kind === "shopping");
  switch (event?.data.route) {
    case "literal": return "按商品名查询";
    case "semantic": return "商品语义召回";
    case "constraints": return "按选购条件核验";
    case "recent": return "重新查询上一款";
    case "model": return "本机 Qwen 选购";
    case "resume": return "恢复选品并重新核验";
    case "clarify": return "需要补充选购条件";
    default: return "只读选购";
  }
}

export function constraintLabel(event: RunEvent) {
  if (event.kind !== "constraint_check") return "";
  switch (event.data.outcome) {
    case "match": return "已核对所选规格、库存和标价";
    case "conflict": return "商品条件冲突";
    case "unknown": return "条件或商品信息待核实";
    case "over_budget": return "标价超出预算";
    default: return "";
  }
}

const taskStates = {
  active: { label: "进行中", hint: "可以继续补充或修改选购条件。" },
  waiting: { label: "等待用户", hint: "请选择本机选购助手，发送“继续任务”或“取消任务”。" },
  resumed: { label: "已恢复", hint: "请查看本轮核实的价格和库存。" },
  cancelled: { label: "已取消", hint: "如需再次选购，请重新说明需求。" },
  clarify: { label: "待补充条件", hint: "请补充信息或说明哪些条件可以调整。" },
  completed: { label: "任务已完成", hint: "" },
  reconfirm: { label: "需重新确认", hint: "原预览已失效。请重新发起售后申请，核对新预览后再确认。" },
  review: { label: "待核账", hint: "请先核实提交结果，避免重复申请。" },
};

// A fresh waiting event supersedes only earlier reviews. An expired preview
// or cancellation remains unusable even when replaying a waiting summary.
function lastConfirmationRequest(run: AgentRun) {
  if (run.status !== "WAITING_CONFIRMATION") return 0;
  return run.events.filter(e => e.kind === "state" && e.data.status === "WAITING_CONFIRMATION").at(-1)?.id ?? 0;
}

// A completed reply can leave a shopping task paused. Only project known
// receipts, never the free-form message, private plan or authorization data.
export function taskSummary(run: AgentRun) {
  const waiting = lastConfirmationRequest(run);
  const receipt = run.events.filter(e => e.kind === "task_progress" &&
    (e.data.status !== "review" || e.id > waiting)).at(-1)?.data;
  const status = run.status === "UNCERTAIN" ? "review" : receipt?.status;
  if (!keyOf(taskStates, status)) return null;
  if (["STOPPED", "FAILED", "INTERRUPTED"].includes(run.status) &&
      status !== "reconfirm" && status !== "cancelled") return null;
  if (status === "review" && run.status === "COMPLETED") return null;
  return {
    status, ...taskStates[status],
    goalVersion: count(receipt?.goal_version), step: count(receipt?.step),
  };
}

export function confirmationPreview(run: AgentRun) {
  if (run.status !== "WAITING_CONFIRMATION" || run.events_complete === false) return;
  const preview = run.events.filter(e => e.kind === "preview").at(-1);
  if (!preview || !preview.data.id || !preview.data.confirmationToken ||
      preview.data.expired || preview.data.policy_changed) return;
  const waiting = lastConfirmationRequest(run);
  if (run.events.some(e => e.kind === "operation" || (e.kind === "error" && e.data.display_only) ||
      (e.kind === "task_progress" && (e.data.status === "reconfirm" || e.data.status === "cancelled" ||
        (e.data.status === "review" && e.id > waiting))))) return;
  return preview.id;
}
