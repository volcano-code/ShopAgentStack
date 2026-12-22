import { Calculator, ClipboardList, ListTree, Network, PackageSearch, Search, ShieldCheck } from "lucide-react";
import { strategies, type Strategy, type SupervisorTrace } from "./supervisorTrace";
import "./supervisor.css";

export const example = "上次买的杯子漏水了，帮我查查怎么申请售后。再找一款容量更大的替代品，价格别超过原来实付的 120%。";

export function SupervisorControls({ local, strategy, onStrategy, enabled, disabled, hasDraft, onToggle, onExample }: {
  local?: boolean; strategy: Strategy; onStrategy: (value: Strategy) => void;
  enabled: boolean; disabled: boolean; hasDraft: boolean;
  onToggle: () => void; onExample: () => void;
}) {
  return <div className="agent-notice agent-hints supervisor-controls" data-enabled={enabled}>
    <div>
      {local ? <strong>本机只读规划</strong> : <button type="button" role="switch" aria-checked={enabled} aria-describedby="supervisor-info"
        disabled={disabled} onClick={onToggle}>
        <span aria-hidden />多角色协作
      </button>}
      {enabled && <select aria-label="执行策略" value={strategy} disabled={disabled}
        onChange={e => onStrategy(e.target.value as Strategy)}>
        {Object.entries(strategies).filter(([k]) => !local || k !== "fixed").map(([k, label]) => <option key={k} value={k}>{label}</option>)}
      </select>}
      {enabled && <button type="button" className="supervisor-example" onClick={onExample}
        disabled={disabled || hasDraft} title={hasDraft ? "请先清空输入框" : example}>填入示例</button>}
    </div>
    <span id="supervisor-info">
      {local ? "Qwen 仅安排查询顺序。系统核验订单、政策与商品，不提交售后。" : enabled
        ? "测试引擎只按规则查询，不下单、不提交售后，未调用真实 AI。"
        : "自动化验收模式使用固定规则，未调用真实 AI。订单查询与售后提交仍连接本地业务服务。"}
      {enabled && !local && strategy === "fixed" && <>
        <br />先查询商品，再用本次会话最新的商品编号。例如“核验组合 G1×2 + G2×1，预算100元，核对售后申请条件”。
      </>}
    </span>
  </div>;
}

const icons = { order: ClipboardList, policy: ShieldCheck, product: Search, candidate: PackageSearch, budget: Calculator };
export function SupervisorSummary({ trace }: { trace: SupervisorTrace }) {
  const { lanes, branch, last } = trace;
  return <section className="supervisor-trace" aria-label="协作轨迹">
    <div className="supervisor-heading">
      <strong><ListTree size={16} aria-hidden />协作轨迹</strong>
      {(trace.strategy || branch) && <span>{trace.strategy || branch}</span>}
    </div>
    {!!lanes.length && <ol>{lanes.map(lane => {
      const Icon = icons[lane.role];
      return <li key={lane.role} data-role={lane.role} data-phase={lane.phase}>
        <b><Icon size={16} aria-hidden />{lane.name}</b>
        <span>{lane.status}</span>
        {!!lane.depends.length && <small>依赖{lane.depends.join("、")}</small>}
      </li>;
    })}</ol>}
    {last?.outcome && <p>{last.label} · {last.outcome}</p>}
    {!!last?.gaps.length && <p className="supervisor-gap">{last.gaps.join("，")}</p>}
  </section>;
}

export function SupervisorTimeline({ trace }: { trace: SupervisorTrace }) {
  const { delegation } = trace;
  return <section className="supervisor-timeline" aria-label="协作明细">
    <strong>协作明细</strong><span>自本轮开始计时</span>
    {trace.decisions.map(d => <div key={d.id} className="supervisor-decision">
      <b>{d.model ? "模型" : ""}{d.revised ? "重新规划" : "计划"}</b> {d.label}
    </div>)}
    {delegation && <div className="supervisor-delegation" data-state={delegation.state}>
      <b><Network size={14} aria-hidden />A2A 政策检索规划</b>
      <strong>{delegation.label}</strong>
      {delegation.reason && <span>{delegation.reason}</span>}
      {delegation.elapsed !== undefined && <span>{delegation.elapsed} ms</span>}
      <span>商城负责检索与条款核验</span>
    </div>}
    <ol>{trace.steps.map(s => <li key={s.id} data-phase={s.phase}>
      <span>{s.elapsed === undefined ? "—" : s.elapsed + " ms"}</span>
      <div>
        <b>{s.name} · {s.label}</b>
        {s.branch && <span>{s.branch}</span>}
        {!!s.depends.length && <span>依赖{s.depends.join("、")}</span>}
        {s.outcome && <span>{s.outcome}</span>}
        {!!s.gaps.length && <span className="supervisor-gap">{s.gaps.join("，")}</span>}
        {s.calls !== undefined && <span>工具调用 {s.calls} 次</span>}
        {s.searches !== undefined && <span>政策检索 {s.searches} 次</span>}
        {s.replans !== undefined && <span>重新规划 {s.replans} 次</span>}
      </div>
    </li>)}</ol>
  </section>;
}
