import { useEffect, useRef, useState } from "react";
import { BookmarkCheck, BookmarkPlus, Check, Pencil, Plus, SlidersHorizontal, Trash2, X } from "lucide-react";
import { token } from "./api";
import { AgentHttpError, createLatch, requestAgent } from "./agentTransport";
import "./shopping-memory.css";

const labels = { material: "偏爱材质", avoid_material: "避开材质", style: "偏好风格", category: "常购品类" };
const sceneNames = {desk:"办公", commute:"通勤", hike:"户外"};
type Scene = keyof typeof sceneNames;
type Key = keyof typeof labels;
const keys = Object.keys(labels) as Key[];
type Choices = Partial<Record<Key, string>>;
const recipients = { self: "本人", father: "爸爸", mother: "妈妈", friend: "朋友" };
const scopeScenes = { any: "通用", ...sceneNames };
const scopeKeys = ["material", "avoid_material", "style"] as const;
type Scope = { recipient: keyof typeof recipients; category: string; scene: keyof typeof scopeScenes };
type ScopeValues = Pick<Choices, typeof scopeKeys[number]>;
type SavedScope = Scope & {
  values: ScopeValues; expires_at: number; version: number; source: "manual"; confirmed: true;
};
type Item = { key: Key; value: string; expires_at: number };
type Preferences = {
  enabled: boolean;
  revision: number;
  items: Item[];
  scopes?: SavedScope[];
  scenes?: {scene: Scene; material:string; expires_at:number}[];
  options: Record<Key, string[]>;
  proposed?: Choices;
};
type TTL = 30 | 90 | 180;
type Change =
  | { action: "set_enabled"; enabled: boolean }
  | { action: "delete"; key: Key }
  | { action: "clear" }
  | { action: "save_scene"; scene:Scene; material:string; ttl_days:TTL; enabled:true }
  | { action: "delete_scene"; scene:Scene }
  | (Scope & { action: "save_scope"; values: ScopeValues; ttl_days: TTL; enabled: true })
  | (Scope & { action: "delete_scope" })
  | { action: "save"; values: Choices; ttl_days: TTL; enabled: true };
type View = { kind: "list" } | { kind:"scene" } | { kind: "edit"; origin: "add" | "edit" | "preview" } |
  { kind: "scope"; editing: boolean } |
  { kind: "confirm"; change: Exclude<Change, { action: "save" | "save_scene" | "save_scope" }> };

// Keep the browser gate aligned with the server's explicit-request vocabulary.
// The preview service alone extracts the permitted fields, including negation checks.
export function isMemoryRequest(message: string) {
  return /记住|记一下|记下|记着|保存.{0,5}偏好|以后都|下次也/u.test(message.normalize("NFKC").replace(/\s/g, ""));
}

function names(value: unknown) {
  return Array.isArray(value) ? keys.filter(k => value.includes(k)).map(k => labels[k]).join("、") : "";
}

export function MemoryEvent({ data }: { data: unknown }) {
  if (!data || typeof data !== "object") return null;
  const { state, applied_keys, overridden_keys } = data as Record<string, unknown>;
  const applied = names(applied_keys), overridden = names(overridden_keys);
  const text = state === "off" ? "未开启" : state === "irrelevant" ? "本轮无需使用" :
    state === "unavailable" ? "暂不可用，本轮未使用" :
    state === "applied" || state === "overridden" ? [
      applied && "已应用" + applied,
      overridden && "本次要求已覆盖" + overridden,
    ].filter(Boolean).join("，") || (state === "applied" ? "本轮已应用" : "本轮以你的要求为准") : "";
  return text ? <span className="memory-event">购物偏好 · {text}</span> : null;
}

export function ShoppingMemoryButton({ onClick }: { onClick: () => void }) {
  return <button className="memory-open" type="button" aria-haspopup="dialog" onClick={onClick}>
    <SlidersHorizontal size={16} aria-hidden />购物偏好
  </button>;
}

function oneTurnDraft(values: Choices) {
  const { category, material, avoid_material, style } = values;
  return "本次忽略长期偏好，" + [
    category && "这次想买" + category, material && "喜欢" + material,
    avoid_material && "尽量不选" + avoid_material, style && "偏爱" + style + "风格",
  ].filter(Boolean).join("，") + "。";
}

function scopeName({ recipient, category, scene }: Scope) {
  return [recipients[recipient], category, scopeScenes[scene]].join(" · ");
}

function validScopes({ scopes, revision, options }: Preferences) {
  if (scopes === undefined) return true;
  return Array.isArray(scopes) && scopes.length <= 80 && scopes.every(s =>
    typeof s.recipient === "string" && Object.hasOwn(recipients, s.recipient) &&
    typeof s.scene === "string" && Object.hasOwn(scopeScenes, s.scene) && options.category.includes(s.category) &&
    s.confirmed === true && s.source === "manual" && Number.isSafeInteger(s.version) && s.version > 0 &&
    s.version <= revision && Number.isSafeInteger(s.expires_at) && Number.isFinite(new Date(s.expires_at * 1000).getTime()) &&
    s.values && typeof s.values === "object" && Object.keys(s.values).length > 0 &&
    Object.entries(s.values).every(([k, v]) => scopeKeys.some(key => k === key && options[key].includes(v))) &&
    (!s.values.material || s.values.material !== s.values.avoid_material)
  ) && new Set(scopes.map(scopeName)).size === scopes.length;
}

function validate(data: Preferences) {
  const valid = (key: Key, value: string) => keys.includes(key) && data.options[key].includes(value);
  if (!data || typeof data.enabled !== "boolean" || !Number.isSafeInteger(data.revision) || data.revision < 0 ||
      !keys.every(k => Array.isArray(data.options?.[k]) && data.options[k].every(v => typeof v === "string" && v)) ||
      !Array.isArray(data.items) || !data.items.every(i => valid(i.key, i.value) &&
        Number.isFinite(i.expires_at) && Number.isFinite(new Date(i.expires_at * 1000).getTime())) ||
      (data.scenes !== undefined && (!Array.isArray(data.scenes) || data.scenes.length > 3 ||
        data.scenes.some(s => !Object.hasOwn(sceneNames,s.scene) || !valid("material",s.material) ||
          !Number.isSafeInteger(s.expires_at) || !Number.isFinite(new Date(s.expires_at * 1000).getTime())))) ||
      !validScopes(data) || new Set(data.items.map(i => i.key)).size !== data.items.length) {
    throw new Error("Invalid preferences");
  }
  return data;
}

function Expiration({ seconds }: { seconds: number }) {
  const date = new Date(seconds * 1000);
  return <time dateTime={date.toISOString()}>{date.toLocaleString("zh-CN", {
    year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
  })} 到期</time>;
}

export function ShoppingMemory({ preview, onClose, onUnauthorized }: {
  preview?: string;
  onClose: (draft?: string) => void;
  onUnauthorized: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const body = useRef<HTMLDivElement>(null);
  const [authorization] = useState(() => token("portal"));
  const controller = useRef<AbortController | null>(null);
  const lock = useRef(createLatch());
  const [data, setData] = useState<Preferences | null>(null);
  const [view, setView] = useState<View>({ kind: "list" });
  const [values, setValues] = useState<Choices>({});
  const [scene,setScene] = useState<Scene>("desk");
  const [sceneMaterial,setSceneMaterial] = useState("");
  const [scope, setScope] = useState<Scope>({ recipient: "self", category: "", scene: "any" });
  const [scopeValues, setScopeValues] = useState<ScopeValues>({});
  const [days, setDays] = useState<TTL>(90);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);

  async function request(body?: object, path = "/shopping-memory") {
    const signal = AbortSignal.any([controller.current!.signal, AbortSignal.timeout(20000)]);
    if (!authorization || authorization !== token("portal")) throw new Error("Session changed");
    const result = await requestAgent<Preferences>(path, authorization, body, undefined, { signal, onUnauthorized });
    if (authorization !== token("portal")) throw new Error("Session changed");
    return validate(result);
  }

  async function read(message?: string, conflict = false) {
    setError(""); setNotice(""); setData(null);
    try {
      const current = message ? await request({ message }, "/shopping-memory/preview") : await request();
      if (message) {
        const proposed: Choices = {};
        for (const key of keys) {
          const value = current.proposed?.[key];
          if (value && current.options[key].includes(value)) proposed[key] = value;
        }
        setData({ ...current, proposed });
        setValues(proposed);
        setView({ kind: "edit", origin: "preview" });
      } else {
        setData(current);
        setView({ kind: "list" });
        if (conflict) setError("购物偏好已变更，已刷新列表。此次修改未重发，请核对后再操作。");
      }
    } catch {
      setError(message ? "未能预览，原话没有发给模型或写入对话。可读取偏好后手动添加。" :
        conflict ? "购物偏好已变更，刷新失败。此次修改未重发，请重新读取。" : "暂时无法读取购物偏好，请稍后再试。");
    }
  }

  useEffect(() => {
    const d = dialog.current!;
    const connection = new AbortController();
    controller.current = connection;
    d.showModal();
    // Ignore an already disposed mount, including StrictMode's setup probe.
    queueMicrotask(() => { if (!connection.signal.aborted) void read(preview); });
    return () => { connection.abort(); d.close(); };
  }, []);
  useEffect(() => {
    if (body.current) {
      body.current.scrollTop = 0;
      body.current.focus({ preventScroll: true });
    }
  }, [view]);

  function changeView(next: View) {
    setNotice(""); setError(""); setDays(90);
    setView(next);
  }

  function openScope(record?: SavedScope) {
    setScope(record ? { recipient: record.recipient, category: record.category, scene: record.scene } :
      { recipient: "self", category: "", scene: "any" });
    setScopeValues(record?.values ?? {});
    changeView({ kind: "scope", editing: !!record });
  }

  function chooseScope(next: Scope) {
    setScope(next);
    setScopeValues({});
    setError("");
  }

  async function commit(change: Change) {
    if (!data || !lock.current.enter()) return;
    setSaving(true); setError(""); setNotice("");
    try {
      const updated = await request({ ...change, revision: data.revision, confirmed: true });
      setData(updated); setValues({}); setView({ kind: "list" });
      setNotice(change.action === "save_scope" ? "专属偏好已保存。" :
        change.action === "delete_scope" ? "专属偏好已删除。" :
        change.action === "save_scene" ? "场景偏好已保存。" :
        change.action === "delete_scene" ? "场景偏好已删除。" :
        change.action === "save" ? "购物偏好已保存。" :
        change.action === "set_enabled" ? change.enabled ? "购物偏好已开启。" : "购物偏好已停用。" :
        change.action === "delete" ? "已删除" + labels[change.key] + "。" : "购物偏好已清空。");
    } catch (e) {
      if (controller.current?.signal.aborted) return;
      if (e instanceof AgentHttpError && e.status === 409) await read(undefined, true);
      else if (e instanceof AgentHttpError && [400, 422].includes(e.status))
        setError("未能保存，请核对所选偏好和有效期。");
      else {
        setData(null);
        setError("暂时无法核实修改结果。请重新读取购物偏好，操作不会自动重发。");
      }
    } finally {
      lock.current.leave();
      setSaving(false);
    }
  }

  const items = data?.items ?? [];
  const scenes = data?.scenes ?? [];
  const scopes = data?.scopes ?? [];
  const total = items.length + scenes.length + scopes.length;
  const duplicate = view.kind === "scope" && !view.editing && scopes.some(s =>
    s.recipient === scope.recipient && s.category === scope.category && s.scene === scope.scene);
  const scopeConflict = !!scopeValues.material && scopeValues.material === scopeValues.avoid_material;
  const previous = scenes.find(s => s.scene===scene);
  const stored = (key: Key) => items.find(item => item.key === key)?.value;
  const effective = (key: Key) => values[key] || stored(key);
  const conflict = !!effective("material") && effective("material") === effective("avoid_material");
  const selected = Object.keys(values).length;
  const fromMessage = view.kind === "edit" && view.origin === "preview";
  const change = view.kind === "confirm" ? view.change : null;
  const confirm = !change ? "" : change.action === "clear" ? "清空" : change.action === "delete" ||
    change.action === "delete_scene" || change.action === "delete_scope" ? "删除" :
    change.enabled ? "开启" : "停用";
  function dismiss() { if (!saving) onClose(); }

  return <dialog ref={dialog} className="modal shopping-memory" aria-label="购物偏好"
    onCancel={e => { e.preventDefault(); dismiss(); }}>
    <div className="modal-title">
      <SlidersHorizontal size={20} aria-hidden /><h2>购物偏好</h2>
      <button className="icon-button" type="button" aria-label="关闭" disabled={saving} onClick={dismiss}><X size={20} /></button>
    </div>
    <div className="memory-body" ref={body} tabIndex={-1} aria-busy={saving}>
      {error && <p className="memory-error" role="alert">{error}</p>}
      {notice && <p className="memory-success" role="status"><Check size={16} />{notice}</p>}
      {!data && !error && <p role="status">{preview ? "正在预览购物偏好…" : "正在读取购物偏好…"}</p>}
      {data && view.kind === "list" && <>
        <div className="memory-status" data-enabled={data.enabled}>
          <div>
            <strong>{data.enabled ? "已开启" : total ? "已停用" : "未开启"}</strong>
            <p>{data.enabled ? "相关购物提问会参考已保存的偏好，本次要求优先。" :
              total ? "停用只会停止使用，已存偏好保留至到期。" : "默认关闭。开启后，助手可以在新对话中参考你的偏好。"}</p>
          </div>
          <button type="button" className="button secondary" onClick={() =>
            changeView({ kind: "confirm", change: { action: "set_enabled", enabled: !data.enabled } })}>
            {data.enabled ? "停用" : "开启"}
          </button>
        </div>
        <p className="memory-usage">仅在支持偏好注入的购物问答中生效。本机只读选品不使用这些记录。</p>
        {items.length ? <ul className="memory-items">{items.map(({ key, value, expires_at }) =>
          <li key={key}>
            <div><strong>{value}</strong><span>{labels[key]}</span><Expiration seconds={expires_at} /></div>
            <button type="button" aria-label={"编辑" + labels[key]} title="编辑" onClick={() => {
              setValues({ [key]: value }); changeView({ kind: "edit", origin: "edit" });
            }}><Pencil size={17} /></button>
            <button type="button" aria-label={"删除" + labels[key]} title="删除" className="memory-danger"
              onClick={() => changeView({ kind: "confirm", change: { action: "delete", key } })}>
              <Trash2 size={17} />
            </button>
          </li>
        )}</ul> : !total && <div className="memory-empty">
          <BookmarkPlus size={32} /><h3>还没有保存偏好</h3>
          <p>可以手动添加，也可以在输入框里说<br />“请记住我喜欢玻璃”。</p>
        </div>}
        <section className="scope-section">
          <h3>专属偏好</h3>
          <p>请说明为谁选购和一个品类，例如“给爸爸推荐一款通勤背包”。默认给本人选购，送礼时不沿用本人偏好。</p>
          <p>本次要求优先，其次是指定场景，最后是通用设置。临时需求不会自动保存。</p>
          <button type="button" className="text-button" onClick={() => openScope()}>
            <Plus size={16} aria-hidden />添加专属偏好
          </button>
          {!!scopes.length && <ul className="memory-items">{scopes.map(s =>
            <li key={scopeName(s)}>
              <div>
                <strong>{scopeName(s)}</strong>
                <p>{scopeKeys.filter(k => s.values[k]).map(k => labels[k] + " " + s.values[k]).join("，")}</p>
                <small>手动设置 · 已确认 · 版本 {s.version}</small>
                <Expiration seconds={s.expires_at} />
              </div>
              <button type="button" aria-label={"编辑" + scopeName(s)} title="编辑" onClick={() => openScope(s)}>
                <Pencil size={17} />
              </button>
              <button type="button" aria-label={"删除" + scopeName(s)} title="删除" className="memory-danger"
                onClick={() => changeView({ kind: "confirm", change: {
                  action: "delete_scope", recipient: s.recipient, category: s.category, scene: s.scene,
                } })}><Trash2 size={17} /></button>
            </li>
          )}</ul>}
        </section>
        <div className="scene-section">
          <h3>水杯场景</h3>
          <p>可为通勤、办公和户外分别选择材质。未明确场景时沿用普通偏好。</p>
          {!!scenes.length && <ul className="memory-items">{scenes.map(s => <li key={s.scene}>
            <div><strong>{s.material}</strong><span>{sceneNames[s.scene]}水杯</span><Expiration seconds={s.expires_at}/></div>
            <button type="button" aria-label={"删除"+sceneNames[s.scene]+"水杯场景"} className="memory-danger"
              onClick={() => changeView({kind:"confirm",change:{action:"delete_scene",scene:s.scene}})}>
              <Trash2 size={17}/></button>
          </li>)}</ul>}
          <button type="button" className="text-button" onClick={() => {
            setScene("desk"); setSceneMaterial(""); changeView({kind:"scene"});
          }}>{scenes.length ? "设置水杯场景" : "添加水杯场景"}</button>
        </div>
        <p className="memory-privacy">删除对话不会删除购物偏好。若要移除偏好，请在这里删除或清空。</p>
      </>}
      {data && !data.enabled && total > 0 && (view.kind === "scene" || view.kind === "edit" || view.kind === "scope") &&
        <p className="memory-resume">保存将重新开启本账户的购物偏好，其他未到期的记录也会恢复使用。</p>}
      {data && view.kind === "scene" && <>
        <h3>设置水杯场景</h3>
        <p>只保存你选定的场景与材质，不保存对话原文。匹配时优先于普通偏爱材质，本次要求和避开项仍然优先。</p>
        <div className="memory-fields">
          <label>使用场景<select aria-label="使用场景" disabled={saving} value={scene} onChange={e => {
            setScene(e.target.value as Scene); setSceneMaterial("");
          }}>{Object.entries(sceneNames).map(([key,name])=><option key={key} value={key}>{name}</option>)}</select></label>
          <label>场景材质<select aria-label="场景材质" disabled={saving} value={sceneMaterial}
              onChange={e=>setSceneMaterial(e.target.value)}>
            <option value="">请选择材质</option>
            {data.options.material.map(value=><option key={value} value={value}>{value}</option>)}
          </select></label>
        </div>
        {previous && <p>将替换原有的{sceneNames[scene]}偏好“{previous.material}”。</p>}
        {sceneMaterial && sceneMaterial===stored("avoid_material") && <p role="alert">该材质在避开项中，请换一种。</p>}
        <p className="memory-privacy">有效期 90 天。保存后开启购物偏好，相关偏好可能随选购问题发送给所选模型。</p>
      </>}
      {data && view.kind === "scope" && <>
        <h3>{view.editing ? "编辑专属偏好" : "添加专属偏好"}</h3>
        {view.editing ? <>
          <p className="scope-identity">{scopeName(scope)}</p>
          <p>保存将替换这组记录并重新计算有效期。留空的项目会被移除。</p>
        </> : <>
          <p>先选择适用范围，再选择偏好。切换范围会清除下方选择。</p>
          <div className="memory-fields scope-fields">
            <label><span>为谁选购</span>
              <select aria-label="为谁选购" value={scope.recipient} disabled={saving}
                onChange={e => chooseScope({ ...scope, recipient: e.target.value as Scope["recipient"] })}>
                {Object.entries(recipients).map(([key, name]) => <option key={key} value={key}>{name}</option>)}
              </select>
            </label>
            <label><span>商品品类</span>
              <select aria-label="商品品类" value={scope.category} disabled={saving}
                onChange={e => chooseScope({ ...scope, category: e.target.value })}>
                <option value="">请选择品类</option>
                {data.options.category.map(value => <option key={value} value={value}>{value}</option>)}
              </select>
            </label>
            <label><span>适用场景</span>
              <select aria-label="适用场景" value={scope.scene} disabled={saving}
                onChange={e => chooseScope({ ...scope, scene: e.target.value as Scope["scene"] })}>
                {Object.entries(scopeScenes).map(([key, name]) => <option key={key} value={key}>{name}</option>)}
              </select>
            </label>
          </div>
        </>}
        {duplicate && <p className="memory-error" role="alert">这组偏好已保存，请返回列表编辑。</p>}
        <div className="memory-fields scope-fields">
          {scopeKeys.map(key => <label key={key}>
            <span>{labels[key]}</span>
            <select aria-label={labels[key]} disabled={saving || duplicate || !scope.category}
              value={scopeValues[key] || ""} onChange={e => {
                const next = { ...scopeValues };
                if (e.target.value) next[key] = e.target.value; else delete next[key];
                setScopeValues(next); setError("");
              }}>
              <option value="">暂不设置</option>
              {data.options[key].map(value => <option key={value} value={value}>{value}</option>)}
            </select>
          </label>)}
        </div>
        {scopeConflict && <p className="memory-error" role="alert">偏爱材质和避开材质不能相同。</p>}
      </>}
      {data && view.kind === "edit" && <>
        <h3>{fromMessage ? "确认要记住的偏好" : view.origin === "edit" ? "编辑偏好" : "添加偏好"}</h3>
        <p>{fromMessage ? "原话不会发给模型或写入对话。确认前不会保存。" :
          "只更新选中的项目，未选择的项目保持原样。"}</p>
        {fromMessage && !Object.keys(data.proposed || {}).length &&
          <p className="memory-hint">没有识别到可保存的偏好。你可以手动选择，或放弃本次操作。</p>}
        <div className="memory-fields">
          {keys.map(key => <label key={key}>
            <span>{labels[key]}</span>
            <select aria-label={labels[key]} disabled={saving} value={values[key] || ""} onChange={e => {
              const next = { ...values };
              if (e.target.value) next[key] = e.target.value; else delete next[key];
              setValues(next); setError("");
            }}>
              <option value="">{stored(key) ? "保留 " + stored(key) : "暂不设置"}</option>
              {data.options[key].map(value => <option value={value} key={value}>{value}</option>)}
            </select>
            {stored(key) && values[key] && <small>{stored(key) === values[key] ? "重新计算有效期" : "将替换 " + stored(key)}</small>}
          </label>)}
        </div>
        {conflict && <p className="memory-error" role="alert">偏爱材质和避开材质不能相同，请检查已有选择。</p>}
      </>}
      {data && (view.kind === "edit" || view.kind === "scope") && <>
        <fieldset className="memory-ttl" disabled={saving}>
          <legend>有效期</legend>
          {([30, 90, 180] as const).map(n => <label key={n}>
            <input type="radio" name="memory-days" value={n} checked={days === n} onChange={() => setDays(n)} />
            {n} 天
          </label>)}
        </fieldset>
        <p className="memory-privacy">
          开启后，相关偏好可能随购物提问发给你选择的模型。删除对话不会删除购物偏好。
          {fromMessage && "选择“仅本次”只会生成可编辑的草稿，不保存偏好，也不自动发送。"}
        </p>
      </>}
      {data && change && <>
        <h3>{change.action === "delete_scope" ? "删除“" + scopeName(change) + "”的专属偏好？" :
          change.action === "delete_scene" ? "删除"+sceneNames[change.scene]+"水杯场景？" :
          change.action === "delete" ? "删除" + labels[change.key] + "？" : confirm + "购物偏好？"}</h3>
        <p>{change.action === "delete_scope" ? "仅删除这组记录，其他偏好不变。删除后无法恢复。" :
          change.action === "delete_scene" ? "删除后新请求将不再使用该场景，普通购物偏好不变。" :
          change.action === "delete" ? "将删除“" + stored(change.key) + "”，删除后无法恢复。" :
          change.action === "clear" ? "将删除全部 " + total + " 项偏好（含场景与专属偏好），清空后无法恢复。开关状态保持不变。" :
          change.enabled ? "助手将在新提问中参考相关偏好，并可能将这些偏好发给你选择的模型。本次明确提出的需求优先。" :
          "停用只会停止使用，不会删除已保存的偏好。重新开启后，未到期的偏好仍可使用。"}</p>
        <p className="memory-privacy">已发送的对话内容不受影响。</p>
      </>}
    </div>
    <div className="memory-actions">
      {!data && error && <button className="button secondary" type="button" onClick={() => void read()}>重新读取</button>}
      {data && view.kind === "list" && <>
        {total > 0 && <button type="button" className="text-button memory-danger"
          onClick={() => changeView({ kind: "confirm", change: { action: "clear" } })}>清空偏好</button>}
        {items.length < keys.length ? <button type="button" className="button" onClick={() => {
          setValues({}); changeView({ kind: "edit", origin: "add" });
        }}><Plus size={16} />添加偏好</button> :
          <button type="button" className="button" onClick={dismiss}>完成</button>}
      </>}
      {data && view.kind !== "list" && <>
        <button type="button" className="text-button" disabled={saving} onClick={() =>
          fromMessage ? dismiss() : changeView({ kind: "list" })}>{fromMessage ? "放弃" : "取消"}</button>
        {fromMessage && <button type="button" className="button secondary"
          disabled={saving || !selected || (!!values.material && values.material === values.avoid_material)}
          onClick={() => onClose(oneTurnDraft(values))}>仅本次</button>}
        {view.kind === "scope" ? <button className="button" type="button"
          disabled={saving || duplicate || !scope.category || !Object.keys(scopeValues).length || scopeConflict}
          onClick={() => void commit({ action: "save_scope", ...scope, values: scopeValues, ttl_days: days, enabled: true })}>
          {saving ? "正在保存…" : data.enabled ? "确认保存专属偏好" : "开启并保存专属偏好"}
        </button> : view.kind==="scene" ? <button className="button" type="button"
          disabled={saving || !sceneMaterial || sceneMaterial===stored("avoid_material")}
          onClick={()=>void commit({action:"save_scene",scene,material:sceneMaterial,ttl_days:90,enabled:true})}>
          确认保存场景</button> : change ? <button className={"button" + (change.action === "set_enabled" ? "" : " memory-remove")}
          type="button" disabled={saving} onClick={() => void commit(change)}>{saving ? "正在处理…" : "确认" + confirm}</button> :
          <button className="button" type="button" disabled={saving || !selected || conflict} onClick={() =>
            void commit({ action: "save", values, ttl_days: days, enabled: true })}>
            <BookmarkCheck size={16} />{saving ? "正在保存…" : data.enabled ? "确认保存" : "开启并记住"}
          </button>}
      </>}
    </div>
  </dialog>;
}
