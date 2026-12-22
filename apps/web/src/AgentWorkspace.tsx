import { Fragment, memo, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { ArrowUp, Plus, Sparkles, Square, RefreshCw, Trash2, ShoppingBag, ReceiptText, ShieldCheck, ArrowUpRight, WifiOff } from "lucide-react";
import { token } from "./api";
import { ProductArt, Modal } from "./ui";
import { AssistantText } from "./AssistantText";
import { HISTORY_BATCH, historyWindow } from "./assistantHistory";
import { historyPath, historyPage, mergeHistory, type HistoryLane } from "./historyPaging";
import { eventPage, eventPagePath, mergeEventPage, readRunComplete } from "./eventPaging";
import "./agent.css";
import { contextReceipt } from "./contextReceipt";
import { executionMetrics } from "./agentMetrics";
import { confirmationPreview, constraintLabel, shoppingLabel, supervisorMode, runSupervisorTrace, taskSummary, type Strategy } from "./supervisorTrace";
import { example as supervisorExample, SupervisorControls, SupervisorSummary, SupervisorTimeline } from "./Supervisor";
import { HandoffButton } from "./Support";
import { isMemoryRequest, MemoryEvent, ShoppingMemory, ShoppingMemoryButton } from "./ShoppingMemory";

import { requestAgent, followAgentRun, applyEvent, createLatch, isActive as active, needsEventPages, type Connection, type AgentRun as Run } from "./agentTransport";

type Session = { id: string; title: string; runs?: Run[] };
type Provider = {
  id: string;
  label: string;
  model: string;
  configured: boolean;
  test?: boolean;
};
const labels: Record<string, string> = {
  QUEUED: "等待处理",
  RUNNING: "正在处理",
  WAITING_CONFIRMATION: "等待你的确认",
  CONFIRMING: "正在提交",
  COMPLETED: "本次回复已完成",
  FAILED: "本次执行未完成",
  STOPPED: "已停止",
  STOPPING: "正在停止",
  UNCERTAIN: "提交结果待核实",
  INTERRUPTED: "服务重启，执行已中断",
};
const toolNames: Record<string, string> = {
  list_my_orders: "查询我的订单",
  get_my_order: "读取订单详情",
  list_my_after_sales: "查询售后进度",
  preview_after_sale: "生成售后预览",
  get_operation_status: "核实操作状态",
  search_policies: "检索已发布政策",
  get_policy_source: "核对政策原文",
  search_products: "查找商品与价格",
  get_product: "核对商品详情与库存",
  compare_products: "对比商品与可售规格",
};
function expired() { window.dispatchEvent(new window.Event("shop_agent_stack-session-expired")); }
function agent<T>(path: string, body?: unknown, method?: string): Promise<T> {
  return requestAgent<T>(path, token("portal"), body, method, { onUnauthorized: expired });
}
const money = (v: unknown) =>
  Number(v ?? 0).toLocaleString("zh-CN", {
    style: "currency",
    currency: "CNY",
  });
// A single product may fill both requested lines, even with the same SKU.
// Keep the line order and take all unit prices from the published SKU snapshot.
function productCard(p: Record<string, unknown>, selection: unknown) {
  const choices = Array.isArray(selection) ? selection.filter(c => c?.evidence_id === p.evidence_id) : [];
  const skus = Array.isArray(p.skus) ? p.skus : [];
  const lines = choices.map(choice => {
    const sku = skus.find(s => s?.id === choice.sku_id);
    if (!Number.isSafeInteger(sku?.id) || sku.id <= 0 || sku.price == null) return null;
    const qty = choice.quantity;
    return { sku: sku.id, price: sku.price, quantity: Number.isSafeInteger(qty) && qty > 0 ? qty : null };
  });
  return { product: p, lines };
}
function BusinessCards({ data, products }: { data: Record<string, unknown>; products: ReturnType<typeof productCard>[] }) {
  const orders = (data.orders || (data.order ? [data.order] : [])) as Record<
    string,
    unknown
  >[];
  const sales = (data.after_sales || []) as Record<string, unknown>[];
  return (
    <div className="agent-cards">
      {products.map(({ product: p, lines }) => (
        <a
          className="agent-data-card agent-product-card"
          key={String(p.id)}
          href={`/app?product=${Number(p.id)}`}
        >
          <ProductArt
            id={Number(p.id)}
            src={String(p.pic || "")}
            alt={String(p.name)}
          />
          <small>商品依据 {String(p.evidence_id)}</small>
          <span>{String(p.name)}</span>
          {!lines.length ? <strong>{money(p.price)}</strong> : lines.map((line, i) => line ? (
            <Fragment key={i}>
              <strong>{money(line.price)}{line.quantity && <small> × {line.quantity} 件</small>}</strong>
              <small>已核验规格 #{line.sku} · 单价</small>
            </Fragment>
          ) : <small key={i}>规格信息待核实</small>)}
          <small>查看商品与当前规格 →</small>
        </a>
      ))}
      {orders.map((o) => (
        <a className="agent-data-card" key={String(o.id)} href="/app/orders">
          <small>订单 #{String(o.id)}</small>
          <strong>{money(o.pay_amount)}</strong>
          <span>
            {["待付款", "待发货", "已发货", "已完成", "已关闭"][
              Number(o.status)
            ] || "其他状态"}
          </span>
          <small>查看订单 →</small>
        </a>
      ))}
      {sales.map((s) => (
        <a
          className="agent-data-card"
          key={String(s.id)}
          href="/app/after-sales"
        >
          <small>
            售后 #{String(s.id)} · 订单 #{String(s.order_id)}
          </small>
          <strong>{money(s.amount)}</strong>
          <span>
            {(
              {
                SUBMITTED: "待受理",
                CLAIMED: "处理中",
                REFUNDED: "已模拟退款",
                REJECTED: "已拒绝",
              } as Record<string, string>
            )[String(s.status)] || String(s.status)}
          </span>
          <small>查看进度 →</small>
        </a>
      ))}
      {data.orders && !orders.length ? (
        <p>还没有订单，去发现好物逛逛吧。</p>
      ) : null}
      {data.after_sales && !sales.length ? <p>目前没有售后申请。</p> : null}
      {data.operation ? (
        <p>
          操作状态：{String((data.operation as Record<string, unknown>).status)}
        </p>
      ) : null}
    </div>
  );
}

const Reply = memo(function Reply({ run }: { run: Run }) {
  const metrics = executionMetrics(run.events);
  const progress = taskSummary(run);
  const trace = runSupervisorTrace(run, active(run));
  const messages = new Map<string, string>();
  const orders = new Map<string, Record<string, unknown>>();
  const sales = new Map<string, Record<string, unknown>>();
  const products = new Map<string, ReturnType<typeof productCard>>();
  const steps: { name: string; id: string; status: "started" | "completed" | "failed" }[] = [];
  for (const e of run.events) {
    if (e.kind === "product_sources") {
      for (const p of (e.data.products || []) as Record<string, unknown>[]) {
        products.set(String(p.id), productCard(p, e.data.selection));
      }
    }
    if (e.kind === "assistant" || e.kind === "assistant_delta") {
      const id = String(e.data.message_id || e.id);
      messages.set(
        id,
        e.kind === "assistant"
          ? String(e.data.text)
          : (messages.get(id) || "") + String(e.data.text),
      );
    }
    if (e.kind === "tool") {
      const id = String(e.data.tool_call_id);
      if (e.data.status === "started") {
        const name = typeof e.data.name === "string" && Object.hasOwn(toolNames, e.data.name)
          ? toolNames[e.data.name] : "业务工具";
        steps.push({ id, name, status: "started" });
      } else if (e.data.status === "completed" || e.data.status === "failed") {
        const step = [...steps]
          .reverse()
          .find((s) => s.id === id && s.status === "started");
        if (step) step.status = e.data.status;
      }
    }
    if (e.kind === "business") {
      for (const o of (e.data.orders ||
        (e.data.order ? [e.data.order] : [])) as Record<string, unknown>[])
        orders.set(String(o.id), o);
      for (const s of (e.data.after_sales || []) as Record<string, unknown>[])
        sales.set(String(s.id), s);
    }
  }
  return (
    <>
      {progress && (
        <div className="agent-task-progress" role="status" aria-label="任务进度" data-status={progress.status}>
          <strong>{progress.label}</strong>
          {progress.goalVersion !== undefined && <small>目标版本 {progress.goalVersion}</small>}
          {progress.step !== undefined && <small>第 {progress.step} 步</small>}
          {progress.hint && <span>{progress.hint}</span>}
        </div>
      )}
      {trace && <SupervisorSummary trace={trace} />}
      <details className="agent-process">
        <summary>
          {active(run) ? "正在处理请求" : "执行过程"} ·{" "}
          {trace ? "协作明细" : steps.filter((s) => s.status === "completed").length + " 项操作已完成"}
        </summary>
        <div className="agent-process-body">
          <section className="agent-metrics" aria-label="本次执行详情">
            <b>{metrics.skill ?? "本次执行详情"}</b>
            {typeof metrics.duration === "number" && <span>用时 {metrics.duration} ms</span>}
            {metrics.first !== null && <span>首次文本 {metrics.first} ms</span>}
            <span>模型调用 {metrics.attempts} 次</span>
            {metrics.fixtureCalls > 0 && <span>测试引擎 {metrics.fixtureCalls} 次</span>}
            {metrics.tokens !== null && <span>已报告 {metrics.tokens.toLocaleString()} tokens</span>}
            {metrics.unknown > 0 && <span>用量未知 {metrics.unknown} 次</span>}
            {metrics.cost !== null && <span title="按 2026 年 12 月 12 日 Flash 高峰未缓存价格估算，账单以服务商为准">参考费用约 ¥{metrics.cost.toFixed(5)}</span>}
            {metrics.trace && <code>Trace ID {metrics.trace}</code>}
          </section>
          {trace && <SupervisorTimeline trace={trace} />}
          {run.events
            .filter((e) => e.kind === "context")
            .map((e) => (
              <p key={e.id}>
                已接续当前会话
                {Number(e.data.dropped_messages) > 0
                  ? "，较早的对话已省略；缺少信息时会再次询问。"
                  : "。"}
                {e.data.strategy === "layered" && <span className="context-receipt">{contextReceipt(e.data)}</span>}
                <MemoryEvent data={e.data.shopping_memory} />
              </p>
            ))}
          {run.events
            .filter((e) => e.kind === "context_update")
            .map((e) => (
              <p key={e.id}>
                {e.data.reset
                  ? "已在本轮重置任务信息。"
                  : "已在本轮整理用户补充的信息，业务结果仍需核实。"}
              </p>
            ))}
          {run.events
            .filter((e) => e.kind === "policy_check")
            .map((e) => (
              <p key={e.id}>
                证据检查 · 第 {String(e.data.attempt)} 次：
                {(
                  {
                    sufficient: "证据可用于回答，仍需校验引用",
                    retry: "需要补查相关政策",
                    clarify: "需要补充适用信息",
                    insufficient: "现有依据不足",
                  } as Record<string, string>
                )[String(e.data.decision)] || "检查结束"}
              </p>
            ))}
          {run.events
            .filter((e) => e.kind === "retrieval")
            .map((e) => (
              <p key={e.id}>
                政策检索：
                {e.data.method === "HYBRID_RRF_RERANK"
                  ? "混合检索与精排"
                  : "关键词检索"}{" "}
                · {String(e.data.count ?? 0)} 条证据 ·{" "}
                {String(e.data.elapsed_ms ?? 0)} ms
              </p>
            ))}
          {steps.map((s, i) => (
            <div className="agent-tool" key={i}>
              {s.status === "completed" ? "✓" : s.status === "failed" ? "×" : active(run) ? "◌" : "–"}{" "}
              {s.name}
              {s.status === "failed" ? " · 失败" : s.status === "started" && (active(run) ? "…" : " · 未完成")}
            </div>
          ))}
          {!steps.length && !trace && (
            <div className="agent-tool">
              {active(run) ? "正在等待模型响应…" : "本轮未调用业务工具"}
            </div>
          )}
        </div>
      </details>
      {run.events.some((e) => e.kind === "retrieval" && e.data.degraded) && (
        <p className="agent-partial" role="status">
          混合检索暂不可用，本次已使用当前有效政策的关键词检索。
        </p>
      )}
      {run.events.map(e => constraintLabel(e) && (
        <p className="agent-constraint" key={e.id}>{constraintLabel(e)}</p>
      ))}
      {[...messages].map(([id, text]) => (
        <div className="agent-text" key={id}>
          <AssistantText text={text} />
        </div>
      ))}
      {active(run) && (
        <span className="agent-stream-status" role="status">
          {trace ? "正在核对并整理结果…" : messages.size ? "正在生成回答…" : "正在连接模型与业务工具…"}
        </span>
      )}
      {messages.size > 0 &&
        ["FAILED", "STOPPED", "INTERRUPTED"].includes(run.status) && (
          <p className="agent-partial">
            以上是已收到的部分内容，本次回答未完整结束。
          </p>
        )}
      {(orders.size > 0 || sales.size > 0 || products.size > 0) && (
        <BusinessCards
          products={[...products.values()]}
          data={{
            ...(orders.size ? { orders: [...orders.values()] } : {}),
            ...(sales.size ? { after_sales: [...sales.values()] } : {}),
          }}
        />
      )}
    </>
  );
});

export function AgentWorkspace({
  signed,
  requestLogin,
}: {
  signed: boolean;
  requestLogin: () => void;
}) {
  const [providers, setProviders] = useState<Provider[]>([]),
    [provider, setProvider] = useState("");
  const [sessions, setSessions] = useState<Session[]>([]),
    [session, setSession] = useState<Session | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<Session | null>(null);
  const [deleteError, setDeleteError] = useState("");
  const [message, setMessage] = useState(""),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const [memory, setMemory] = useState<{ preview?: string } | null>(null);
  const [once, setOnce] = useState(false);
  const wantsMemory = isMemoryRequest(message);
  const currentProvider = providers.find((p) => p.id === provider);
  const configured = currentProvider?.configured;
  const [supervise, setSupervise] = useState(false);
  const [strategy, setStrategy] = useState<Strategy>("fixed");
  const local = currentProvider?.id === "local_qwen";
  const activeStrategy = local && strategy === "fixed" ? "plan_execute" : strategy;
  const collaboration = supervisorMode(currentProvider, supervise, activeStrategy);
  const mutation = useRef(createLatch());
  const selected = useRef(0);
  const selectionRequest = useRef<AbortController | null>(null);
  const pageRequest = useRef<AbortController | null>(null);
  const detailReaders = useRef(new Map<string, AbortController>());
  const detailFailed = useRef(new Set<string>());
  const [detailError, setDetailError] = useState<Record<string, boolean>>({});
  const [detailRevision, setDetailRevision] = useState(0);
  function cancelDetailReaders() {
    for (const controller of detailReaders.current.values()) controller.abort();
    detailReaders.current.clear();
    detailFailed.current.clear();
    setDetailError({});
  }
  function retryDetail(id: string) {
    detailFailed.current.delete(id);
    setDetailError(old => {
      const next = { ...old };
      delete next[id];
      return next;
    });
    setDetailRevision(n => n + 1);
  }
  const [loadingSession, setLoadingSession] = useState(false);
  const [loadingPage, setLoadingPage] = useState(false);
  const [pageError, setPageError] = useState("");
  const [pages, setPages] = useState<{ sid: string; history: string | null; attention: string | null; remaining: number } | null>(null);
  const pageLatch = useRef(createLatch());
  const pageSeen = useRef(new Set<string>());
  const attentionIncomplete = !!pages?.attention && pages.sid === session?.id;
  const readingHistory = loadingSession || loadingPage || attentionIncomplete ||
    (session?.runs || []).some(r => r.events_complete === false && !["COMPLETED", "FAILED", "STOPPED"].includes(r.status));

  const alive = useRef(true);
  const [connection, setConnection] = useState<Connection>("idle");
  const [streamRevision, setStreamRevision] = useState(0);
  const [pendingAction, setPendingAction] = useState<string | null>(null);
  const [inspectedRun, setInspectedRun] = useState<string | null>(null);
  useEffect(() => { alive.current = true; return () => { alive.current = false; selected.current++; selectionRequest.current?.abort(); pageRequest.current?.abort(); for (const controller of detailReaders.current.values()) controller.abort(); }; }, []);
  const scroller = useRef<HTMLDivElement>(null);
  const composerInput = useRef<HTMLTextAreaElement>(null);
  function closeMemory(draft?: string) {
    const restoreInput = memory?.preview !== undefined;
    setMemory(null);
    if (draft) {
      setMessage(draft);
      setOnce(true);
    }
    if (restoreInput) requestAnimationFrame(() => composerInput.current?.focus());
  }
  function discardMemoryDraft() {
    if (once || wantsMemory) { setMessage(""); setOnce(false); }
  }
  useLayoutEffect(() => {
    function resize() {
      const input = composerInput.current;
      if (!input) return;
      input.style.height = "auto";
      input.style.height = `${input.scrollHeight}px`;
    }
    resize();
    window.addEventListener("resize", resize);
    return () => window.removeEventListener("resize", resize);
  }, [message]);
  const followBottom = useRef(true);
  const runs = session?.runs || [];
  const [history, setHistory] = useState<{ sid: string | null; recent: number }>({ sid: null, recent: HISTORY_BATCH });
  const recent = history.sid === session?.id ? history.recent : HISTORY_BATCH;
  const visibleHistory = useMemo(() => historyWindow(runs, recent, pendingAction || inspectedRun), [runs, recent, pendingAction, inspectedRun]);
  // Hydrate visible and actionable summaries only, at most two read-only page
  // requests at once. Each response is capped by the server's row/byte budget.
  useEffect(() => {
    if (!signed || !session || loadingSession || detailReaders.current.size >= 2) return;
    const sid = session.id, version = selected.current;
    const visible = new Set(visibleHistory.visible.map(r => r.id));
    const run = runs.find(r => needsEventPages(r) &&
      (visible.has(r.id) || !["COMPLETED", "FAILED", "STOPPED"].includes(r.status)) &&
      !detailFailed.current.has(r.id) && !detailReaders.current.has(r.id));
    if (!run) return;
    const controller = new AbortController();
    detailReaders.current.set(run.id, controller);
    const after = run.events_after ?? 0;
    void (async () => {
      try {
        const value = await requestAgent<unknown>(eventPagePath(run.id, after), token("portal"), undefined, undefined,
          { signal: AbortSignal.any([controller.signal, AbortSignal.timeout(60000)]), onUnauthorized: expired });
        const page = eventPage(value, after);
        if (controller.signal.aborted || !alive.current || selected.current !== version) return;
        setSession(current => current?.id === sid ? {
          ...current, runs: current.runs?.map(r => r.id === run.id ? mergeEventPage(r, page) : r),
        } : current);
      } catch {
        if (controller.signal.aborted || !alive.current || selected.current !== version) return;
        detailFailed.current.add(run.id);
        setDetailError(old => ({ ...old, [run.id]: true }));
      } finally {
        detailReaders.current.delete(run.id);
        if (alive.current && selected.current === version) setDetailRevision(n => n + 1);
      }
    })();
  // Page completion and session selection trigger the next bounded read.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [session?.id, signed, loadingSession, runs, visibleHistory, detailRevision]);
  const historyAnchor = useRef<{ sid: string; top: number; height: number } | null>(null);
  async function loadHistory(lane: HistoryLane) {
    if (!session || !pages || pages.sid !== session.id || !pages[lane] || loadingSession || !pageLatch.current.enter()) return;
    const sid = session.id, version = selected.current, cursor = pages[lane]!;
    const controller = new AbortController(); pageRequest.current = controller;
    setLoadingPage(true); setPageError("");
    try {
      const value = await requestAgent<unknown>(historyPath(sid, lane, cursor), token("portal"), undefined, undefined,
        { signal: AbortSignal.any([controller.signal, AbortSignal.timeout(60000)]), onUnauthorized: expired });
      if (controller.signal.aborted || !alive.current || selected.current !== version) return;
      const page = historyPage(value, sid, lane, cursor);
      if (page.next_cursor && pageSeen.current.has(`${lane}:${page.next_cursor}`)) throw new Error();
      if (page.next_cursor) pageSeen.current.add(`${lane}:${page.next_cursor}`);
      const el = scroller.current;
      if (el) historyAnchor.current = { sid, top: el.scrollTop, height: el.scrollHeight };
      followBottom.current = false;
      setSession(old => old?.id === sid ? { ...old, runs: mergeHistory(old.runs || [], page.runs) } : old);
      setPages(old => old?.sid === sid ? { ...old, [lane]: page.next_cursor, ...(lane === "attention" ? { remaining: page.remaining } : {}) } : old);
      if (lane === "history") setHistory(old => ({ sid, recent: (old.sid === sid ? old.recent : HISTORY_BATCH) + HISTORY_BATCH }));
    } catch {
      if (!controller.signal.aborted && alive.current && selected.current === version)
        setPageError("历史加载未完成，现有记录保留。可重试读取或重新打开会话，不会重发业务操作。");
    } finally {
      pageLatch.current.leave();
      if (pageRequest.current === controller) pageRequest.current = null;
      if (alive.current && selected.current === version) setLoadingPage(false);
    }
  }
  function revealHistory() {
    if (loadingSession || loadingPage) return;
    if (!visibleHistory.hidden && pages?.history) { void loadHistory("history"); return; }
    const el = scroller.current;
    if (!session || !el) return;
    followBottom.current = false;
    historyAnchor.current = { sid: session.id, top: el.scrollTop, height: el.scrollHeight };
    setHistory({ sid: session.id, recent: recent + HISTORY_BATCH });
  }
  useLayoutEffect(() => {
    const anchor = historyAnchor.current, el = scroller.current;
    historyAnchor.current = null;
    if (anchor && el && anchor.sid === session?.id) el.scrollTop = anchor.top + el.scrollHeight - anchor.height;
  }, [recent, session?.id, runs]);
  const executing = runs.some(active);
  const pendingRequest = useRef<{
    text: string;
    provider: string;
    supervisor: boolean;
    strategy: Strategy;
    sid: string;
    id: string;
  } | null>(null);
  function replaceRun(run: Run) {
    setSession((s) =>
      s
        ? { ...s, runs: (s.runs || []).map((r) => (r.id === run.id ? { ...r, ...run } : r)) }
        : s,
    );
  }
  async function removeSession() {
    if (!deleteTarget || pendingAction || readingHistory || !mutation.current.enter()) return;
    setBusy(true);
    setDeleteError("");
    try {
      await agent("/sessions/" + deleteTarget.id, undefined, "DELETE");
      if (!alive.current) return;
      setSessions((items) => items.filter((s) => s.id !== deleteTarget.id));
      if (session?.id === deleteTarget.id) {
        setSession(null);
        setMessage(""); setOnce(false);
        pendingRequest.current = null;
        setError("");
      }
      if (sessionStorage.getItem("shop_agent_stack_session") === deleteTarget.id)
        sessionStorage.removeItem("shop_agent_stack_session");
      setDeleteTarget(null);
    } catch (e) {
      setDeleteError((e as Error).message);
    } finally {
      mutation.current.leave();
      if (alive.current) setBusy(false);
    }
  }
  async function select(id: string) {
    if (id !== session?.id) discardMemoryDraft();
    const version = ++selected.current;
    selectionRequest.current?.abort(); pageRequest.current?.abort(); cancelDetailReaders();
    const controller = new AbortController(); selectionRequest.current = controller;
    setLoadingSession(true); setLoadingPage(false); setPageError("");
    try {
      const read = async (lane: HistoryLane) => historyPage(await requestAgent<unknown>(historyPath(id, lane), token("portal"), undefined, undefined,
        { signal: AbortSignal.any([controller.signal, AbortSignal.timeout(60000)]), onUnauthorized: expired }), id, lane);
      const [normal, attention] = await Promise.all([read("history"), read("attention")]);
      if (controller.signal.aborted || !alive.current || selected.current !== version) return;
      const s = { id, title: normal.title, runs: mergeHistory(normal.runs, attention.runs) };
      setPages({ sid: id, history: normal.next_cursor, attention: attention.next_cursor, remaining: attention.remaining });
      pageSeen.current = new Set([normal.next_cursor && `history:${normal.next_cursor}`, attention.next_cursor && `attention:${attention.next_cursor}`].filter((v): v is string => !!v));
      followBottom.current = true;
      setInspectedRun(null);
      setHistory({ sid: id, recent: HISTORY_BATCH });
      setSession(s);
      sessionStorage.setItem("shop_agent_stack_session", id);
      setError("");
      setStreamRevision(value => value + 1);
    } catch (e) {
      if (!alive.current || selected.current !== version) return;
      setError((e as Error).message);
    } finally {
      if (alive.current && selected.current === version) setLoadingSession(false);
    }
  }
  useEffect(() => {
    let mounted = true;
    if (!signed) {
      setSession(null); setSessions([]); setProviders([]); setSupervise(false); setStrategy("fixed");
      setMemory(null); setOnce(false); setMessage(""); pendingRequest.current = null;
      return;
    }
    agent<{ providers: Provider[]; default_provider: string }>("/settings")
      .then((settings) => {
        const p = settings.providers;
        if (mounted) {
          setProviders(p);
          setProvider(
            p.find((x) => x.configured && x.id === settings.default_provider)
              ?.id ||
              p.find((x) => x.configured)?.id ||
              p[0]?.id ||
              "",
          );
        }
      })
      .catch((e) => { if (mounted) setError(e.message); });
    if (signed)
      agent<Session[]>("/sessions")
        .then((s) => {
          if (mounted) {
            setSessions(s);
            const id = sessionStorage.getItem("shop_agent_stack_session");
            if (id && s.some((x) => x.id === id)) void select(id);
          }
        })
        .catch((e) => { if (mounted) setError(e.message); });
    return () => {
      mounted = false;
    };
  }, [signed]);
  const liveId = runs.find(run => active(run) && !needsEventPages(run))?.id;
  useEffect(() => {
    if (!liveId || !signed) { setConnection("idle"); return; }
    const controller = new AbortController();
    const sid = session?.id;
    void followAgentRun(liveId, token("portal"), {
      signal: controller.signal,
      cursor: runs.find(r => r.id === liveId)?.events.at(-1)?.id || 0,
      onUnauthorized: expired,
      onConnection: setConnection,
      readSnapshot: (rid, auth, signal) => readRunComplete(rid, auth, { signal, onUnauthorized: expired }),
      onEvent: event => setSession(current => {
        if (!current || controller.signal.aborted || current.id !== sid) return current;
        return { ...current, runs: current.runs?.map(run => {
          if (run.id !== liveId || needsEventPages(run)) return run;
          const next = applyEvent(run, event);
          return active(next) ? next : { ...next, events_complete: true };
        }) };
      }),
      onSnapshot: snapshot => setSession(current => {
        if (!current || controller.signal.aborted || current.id !== sid) return current;
        return { ...current, runs: current.runs?.map(run =>
          run.id === liveId && !needsEventPages(run) ? { ...run, ...snapshot } : run) };
      }),
    });
    return () => controller.abort();
    // Only subscription identity changes restart the bounded, read-only stream.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [liveId, session?.id, signed, streamRevision]);
  useEffect(() => {
    const el = scroller.current;
    if (el && followBottom.current) el.scrollTop = el.scrollHeight;
  }, [runs.at(-1)?.events.length, session?.id]);
  async function send() {
    if (!signed || !message.trim() || memory || busy || executing || readingHistory || pendingAction) return;
    // A preference request never creates a conversation or an agent run.
    if (wantsMemory) {
      setMemory({ preview: message.trim() });
      setMessage(""); setOnce(false); setError("");
      return;
    }
    if (!configured || !mutation.current.enter()) return;
    setBusy(true);
    setError("");
    followBottom.current = true;
    try {
      const s = session || (await agent<Session>("/sessions", {}));
      if (!alive.current) return;
      if (!session) {
        setSession({ ...s, runs: [] });
        sessionStorage.setItem("shop_agent_stack_session", s.id);
      }
      if (!alive.current) return;
      const text = message.trim();
      if (
        !pendingRequest.current ||
        pendingRequest.current.text !== text ||
        pendingRequest.current.provider !== provider ||
        pendingRequest.current.supervisor !== collaboration.enabled ||
        pendingRequest.current.strategy !== activeStrategy ||
        pendingRequest.current.sid !== s.id
      )
        pendingRequest.current = {
          text,
          provider,
          supervisor: collaboration.enabled,
          strategy: activeStrategy,
          sid: s.id,
          id: crypto.randomUUID(),
        };
      const run = await agent<Run>(`/sessions/${s.id}/runs`, {
        message: text,
        provider,
        request_id: pendingRequest.current.id,
        ...collaboration.payload,
      });
      if (!alive.current) return;
      setSession((old) => ({
        ...s,
        runs: [...(old?.runs || []).filter((r) => r.id !== run.id), run],
      }));
      setMessage(""); setOnce(false);
      pendingRequest.current = null;
      const list = await agent<Session[]>("/sessions");
      if (alive.current) setSessions(list);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      mutation.current.leave();
      if (alive.current) setBusy(false);
    }
  }
  async function action(
    run: Run,
    kind: string,
    preview?: Record<string, unknown>,
  ) {
    if (loadingSession || pendingAction || (["confirm", "reconcile"].includes(kind) && readingHistory) ||
        (kind === "confirm" && run.events_complete === false) || !mutation.current.enter()) return;
    setInspectedRun(run.id);
    setBusy(true); setError("");
    try {
      const result = await agent<Run>(`/runs/${run.id}/${kind}`, kind === "confirm"
        ? { operation_id: preview!.id, confirmation_token: preview!.confirmationToken } : {});
      if (!alive.current) return;
      replaceRun(result); setPendingAction(null);
      setStreamRevision(value => value + 1);
    } catch {
      if (!alive.current) return;
      setPendingAction(run.id);
      setError("请求结果暂未核实。不会自动重发，请先读取服务器状态；停止生成不代表撤销已提交的业务。");
    } finally { mutation.current.leave(); if (alive.current) setBusy(false); }
  }
  async function checkAction(id: string) {
    if (!mutation.current.enter()) return;
    setBusy(true);
    try {
      // Read bounded pages; no unbounded run snapshot during uncertain
      // business-result verification and never retry the original POST.
      const result = await readRunComplete(id, token("portal"), { onUnauthorized: expired });
      if (!alive.current) return;
      replaceRun(result); setPendingAction(null); setError("");
      setStreamRevision(value => value + 1);
    } catch { if (alive.current) setError("暂时无法核实，原请求不会自动重发。请稍后再读取状态。"); }
    finally { mutation.current.leave(); if (alive.current) setBusy(false); }
  }
  return (
    <div className="page agent-page">
      {!signed ? (
        <div className="agent-empty">
          <Sparkles size={32} />
          <h2>从你的第一句开始</h2>
          <p>登录后，可查询属于你的订单与售后进度。</p>
          <button className="button" onClick={requestLogin}>
            登录使用助手
          </button>
        </div>
      ) : (
        <div className="agent-layout">
          <aside className="agent-history">
            <button
              className="button secondary"
              disabled={busy || executing || readingHistory || Boolean(pendingAction)}
              onClick={() => {
                selected.current++;
                selectionRequest.current?.abort(); pageRequest.current?.abort(); cancelDetailReaders();
                setPages(null); setLoadingSession(false); setLoadingPage(false); setPageError("");
                setSession(null);
                discardMemoryDraft();
                sessionStorage.removeItem("shop_agent_stack_session");
                setError("");
              }}
            >
              <Plus size={16} />
              新对话
            </button>
            <small>最近对话</small>
            {sessions.map((s) => (
              <div key={s.id} className={`agent-session-row ${s.id === session?.id ? "selected" : ""}`}>
              <button
                className="agent-session-title"
                title={s.title}
                disabled={busy || Boolean(pendingAction)}
                onClick={() => void select(s.id)}
              >
                {s.title}
              </button>
              <button className="agent-session-delete" aria-label={`删除对话：${s.title}`}
                title="删除对话" disabled={busy || Boolean(pendingAction) || (s.id === session?.id && executing)}
                onClick={() => { setDeleteError(""); setDeleteTarget(s); }}>
                <Trash2 size={15} />
              </button>
              </div>
            ))}
            {!sessions.length && <p>你的对话会保存在这里。</p>}
          </aside>
          <section className="agent-conversation" aria-label="助手会话">
            <div className="agent-toolbar">
              <span className="agent-toolbar-mark"><Sparkles size={20} /></span>
              <div className="agent-toolbar-title"><strong>购物助手</strong><small>有依据的回答 · 由你确认的操作</small></div>
              <HandoffButton
                initialTitle={runs.at(-1)?.input || ""}
                excerpt={runs
                  .slice(-3)
                  .map(
                    (r) =>
                      `客户：${r.input}\n助手：${r.events
                        .filter((e) => e.kind === "assistant")
                        .map((e) => String(e.data.text))
                        .join("\n")}`,
                  )
                  .join("\n\n")
                  .slice(0, 6000)}
              />
              <label>
                模型
                <select
                  aria-label="选择模型服务"
                  value={provider}
                  disabled={busy || executing || readingHistory || Boolean(pendingAction)}
                  onChange={(e) => { setProvider(e.target.value); setSupervise(false); }}
                >
                  {providers.map((p) => (
                    <option value={p.id} key={p.id} disabled={!p.configured}>
                      {p.label}
                      {p.model ? ` · ${p.model}` : ""}
                      {!p.configured ? " · 未配置" : ""}
                    </option>
                  ))}
                </select>
              </label>
              {session && (
                <button
                  className="icon-button"
                  aria-label="刷新会话"
                  disabled={busy || loadingSession}
                  onClick={() => { setSupervise(false); void select(session.id); }}
                >
                  <RefreshCw size={16} />
                </button>
              )}
            </div>
            {!providers.some((p) => p.configured) && (
              <div className="agent-notice">
                还没有可用模型。
                <a href="/app/settings?tab=models">前往模型设置</a>，保存你的
                API Key 后即可开始对话。
              </div>
            )}
            {collaboration.available ? (
              <SupervisorControls
                enabled={collaboration.enabled}
                local={local} strategy={activeStrategy} onStrategy={setStrategy}
                disabled={busy || executing || readingHistory || Boolean(pendingAction)}
                hasDraft={!!message}
                onToggle={() => setSupervise(value => !value)}
                onExample={() => {
                  if (message) return;
                  setMessage(supervisorExample);
                  composerInput.current?.focus();
                }}
              />
            ) : provider === "local_shop" ? (
              <div className="agent-notice agent-hints">
                只读选购 · 可问“烘焙时想称重”或“比较无线鼠标和键盘”。可选范围取决于本机目录，价格和库存以商城查询为准。中断后可在 5 分钟内原样重发。
                <br />用本次会话最新的商品编号，例如“核验组合 G1×2 + G2×1，预算100元”。按规则核验商品，不查售后政策，不下单。
              </div>
            ) : currentProvider?.test && (
              <div className="agent-notice">
                自动化验收模式：使用固定规则响应，未调用真实
                AI。订单查询与售后提交仍连接真实本地业务服务。
              </div>
            )}
            <div
              className="agent-messages"
              ref={scroller}
              onScroll={(e) => {
                const el = e.currentTarget;
                followBottom.current =
                  el.scrollHeight - el.scrollTop - el.clientHeight < 100;
              }}
            >
              {!runs.length && (
                <div className="agent-empty">
                  <div className="agent-orb">
                    <Sparkles size={30} />
                  </div>
                  <span className="agent-kicker">SHOPPING, WITH CLARITY</span>
                  <h2>把问题交给助手，<br />把决定留给自己。</h2>
                  <p>
                    查商品、核对订单、了解售后政策。重要操作先预览，再由你确认；不支持联网搜索。
                  </p>
                  <div className="agent-suggestions">
                    {[
                      { text: "查询我的订单", note: "核对你的订单与当前状态", icon: ReceiptText },
                      { text: "查询我的售后进度", note: "查看申请进度与处理结果", icon: ShieldCheck },
                      { text: "帮我查找马克杯", note: "以实时商品信息为准", icon: ShoppingBag },
                    ].map(({ text, note, icon: Icon }) => (
                      <button type="button" key={text} onClick={() => { setMessage(text); setOnce(false); composerInput.current?.focus(); }}>
                        <Icon size={22} /><strong>{text}</strong><span>{note}</span><ArrowUpRight className="suggestion-arrow" size={16} />
                      </button>
                    ))}
                  </div>
                </div>
              )}
              {(visibleHistory.hidden > 0 || (pages?.sid === session?.id && pages?.history)) && <div className="agent-history-window">
                <button type="button" className="button secondary" disabled={loadingSession || loadingPage} onClick={revealHistory}>
                  {loadingPage ? "正在读取历史…" : "显示更早的对话"}
                </button>
                <small>历史按需读取，不删除内容，不改变模型上下文；需关注的旧操作单独读取。</small>
              </div>}
              {attentionIncomplete && <div className="agent-history-window" role="status">
                <strong>还有 {pages?.remaining} 轮需关注记录未加载</strong>
                <small>包含待确认、结果待核实或中断记录。请先读取全部需关注记录，再发送或确认操作。</small>
                <button type="button" className="button secondary" disabled={loadingPage || loadingSession} onClick={() => void loadHistory("attention")}>读取更多待处理记录</button>
              </div>}
              {loadingSession && <p role="status">正在读取会话历史…</p>}
              {pageError && <p className="error" role="alert">{pageError}</p>}
              {visibleHistory.visible.map((run) => (
                <article className="agent-turn" key={run.id} data-run-id={run.id}>
                  <div className="agent-user">{run.input}</div>
                  <div className="agent-answer">
                    <small className="agent-state" data-status={run.status}>
                      <Sparkles size={14} />
                      {labels[run.status] || run.status}
                      {run.provider === "fixture" ? " · 非 AI 验收" : run.provider === "local_qwen" ? " · 本机 Qwen 规划" : run.provider === "local_shop" ? " · " + shoppingLabel(run.events) : ""}
                    </small>
                    {needsEventPages(run) && (
                      <p className="agent-partial" role="status">
                        {detailError[run.id] ? "本轮历史记录读取未完成，已有内容保留；不会自动提交任何业务。" :
                          "正在按页读取本轮历史记录…"}
                        {detailError[run.id] && <button type="button" className="text-button" onClick={() => retryDetail(run.id)}>重试读取记录</button>}
                      </p>
                    )}
                    <Reply run={run} />
                    {run.events
                      .filter((e) => e.kind === "citations")
                      .map((e) => (
                        <div className="agent-citations" key={e.id}>
                          <small>回答依据 · 打开核对当前版本</small>
                          <div className="agent-cards">
                            {(e.data.sources as Record<string, unknown>[]).map(
                              (s) => (
                                <a
                                  className="agent-data-card"
                                  key={String(s.citation_id)}
                                  href={`/app/policies?policy=${Number(s.policy_id)}&version=${Number(s.version)}#clause-${Number(s.clause_no)}`}
                                >
                                  <strong>{String(s.title)}</strong>
                                  <span>
                                    V{String(s.version)} · 条款{" "}
                                    {String(s.clause_no)}
                                  </span>
                                  <small>{String(s.text)}</small>
                                  <span>查看原文 →</span>
                                </a>
                              ),
                            )}
                          </div>
                        </div>
                      ))}
                    {run.events.map((e) =>
                      e.kind === "error" ? (
                        <p className="error" key={e.id}>
                          {String(e.data.message)}
                        </p>
                      ) : e.kind === "preview" ? (
                        <div className="agent-preview" key={e.id}>
                          <small>请核对 · 整单售后申请</small>
                          <h3>订单 #{String(e.data.order_id)}</h3>
                          <strong>{money(e.data.amount)}</strong>
                          <p>原因：{String(e.data.reason)}</p>
                          <small>
                            预览有效至{" "}
                            {new Date(
                              String(e.data.expires_at),
                            ).toLocaleTimeString("zh-CN")}
                            ，提交申请不代表退款已完成。
                          </small>
                          {confirmationPreview(run) === e.id && (
                            <div className="agent-actions">
                              <button
                                className="button"
                                disabled={busy || readingHistory || Boolean(pendingAction)}
                                onClick={() =>
                                  void action(run, "confirm", e.data)
                                }
                              >
                                确认提交售后
                              </button>
                              <button
                                className="button secondary"
                                disabled={busy || loadingSession || Boolean(pendingAction)}
                                onClick={() => void action(run, "stop")}
                              >
                                取消申请
                              </button>
                            </div>
                          )}
                        </div>
                      ) : e.kind === "operation" ? (
                        <div className="agent-success" key={e.id}>
                          ✓ 售后申请已提交 · 编号 #{String(e.data.case_id)}
                          <a href="/app/after-sales">查看售后进度 →</a>
                        </div>
                      ) : null,
                    )}
                    {run.status === "UNCERTAIN" && (
                      <button
                        className="button secondary"
                        disabled={busy || readingHistory || Boolean(pendingAction)}
                        onClick={() => void action(run, "reconcile")}
                      >
                        核实提交结果
                      </button>
                    )}
                    {["QUEUED", "RUNNING"].includes(run.status) && (
                      <button
                        className="text-button"
                        disabled={busy || loadingSession || Boolean(pendingAction)}
                        onClick={() => void action(run, "stop")}
                      >
                        <Square size={12} />
                        停止生成
                      </button>
                    )}
                  </div>
                </article>
              ))}
            </div>
            {(connection === "reconnecting" || connection === "paused") && (
              <div className="agent-connection" role="status">
                <WifiOff size={18} /><div><strong>{connection === "paused" ? "进度连接已暂停" : "正在恢复进度连接"}</strong>
                <span>已接收内容保留。只读取原任务进度，不会重新提交请求。</span></div>
                {connection === "paused" && <button className="button secondary" type="button" onClick={() => setStreamRevision(value => value + 1)}>重新连接进度</button>}
              </div>
            )}
            {pendingAction && <div className="agent-connection" role="status"><ShieldCheck size={18} /><span>先核实，再继续操作</span>
              <button className="button secondary" disabled={busy} onClick={() => void checkAction(pendingAction)}>读取服务器状态</button></div>}
            {error && (
              <p className="error" role="alert">
                {error}
              </p>
            )}
            <form
              className="agent-composer"
              onSubmit={(e) => {
                e.preventDefault();
                void send();
              }}
            >
              {(once || wantsMemory) && <div className="memory-composer-note" role="status">
                {wantsMemory ? "先预览购物偏好，原话不会发给模型或写入对话。" :
                  "仅本次使用，未保存为偏好。补充需求后再发送，消息会留在本对话。"}
              </div>}
              <textarea
                ref={composerInput}
                rows={3}
                aria-label="发送给购物助手"
                placeholder="向助手提问，或描述你需要的帮助…"
                maxLength={2000}
                value={message}
                onChange={(e) => { setMessage(e.target.value); if (!e.target.value) setOnce(false); }}
                onKeyDown={(e) => {
                  if (
                    e.key === "Enter" &&
                    !e.shiftKey &&
                    !e.nativeEvent.isComposing
                  ) {
                    e.preventDefault();
                    void send();
                  }
                }}
              />
              <div className="agent-composer-toolbar">
                <ShoppingMemoryButton onClick={() => setMemory({})} />
                <span className="agent-composer-hint">
                  Enter 发送 <span>· Shift + Enter 换行</span>
                </span>
                {message.length > 0 && (
                  <small className="agent-character-count">
                    {message.length} / 2000
                  </small>
                )}
                <button
                  className="button"
                  aria-label="发送消息"
                  disabled={
                    busy ||
                    executing ||
                    readingHistory ||
                    Boolean(pendingAction) ||
                    !message.trim() ||
                    (!wantsMemory && !configured)
                  }
                >
                  <ArrowUp size={20} />
                </button>
              </div>
            </form>
            <small className="agent-footnote">
              业务状态以订单和售后记录为准
            </small>
          </section>
        </div>
      )}
      {signed && memory && (
        <ShoppingMemory preview={memory.preview} onClose={closeMemory} onUnauthorized={expired} />
      )}
      {deleteTarget && (
        <Modal title="删除对话" onClose={() => { if (!busy) setDeleteTarget(null); }}>
          <p>确定删除“{deleteTarget.title}”吗？</p>
          <p className="muted">将删除这段对话的消息、执行记录与会话记忆，无法恢复。删除对话不会删除购物偏好。已创建的订单、售后和人工咨询不受影响。</p>
          {deleteError && <p className="error" role="alert">{deleteError}</p>}
          <div className="input-row">
            <button className="button secondary" disabled={busy} onClick={() => setDeleteTarget(null)}>取消</button>
            <button className="button" disabled={busy} onClick={() => void removeSession()}>{busy ? "正在删除…" : "确认删除"}</button>
          </div>
        </Modal>
      )}
    </div>
  );
}
