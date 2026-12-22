import test from "node:test";
import assert from "node:assert/strict";
import {EventDecoder, applyEvent, createLatch, followAgentRun, requestAgent, runValue, AgentHttpError} from "../src/agentTransport.ts";
const enc = new TextEncoder();
const event = (id, text="你好") => ({id,kind:"assistant_delta",data:{message_id:"m",text}});
const frame = (e,nl="\n") => `id: ${e.id}${nl}data: ${JSON.stringify(e)}${nl}${nl}`;
const run = (status="RUNNING",events=[]) => ({id:"r",input:"合成请求",provider:"fixture",status,events});
const response = text => new Response(text,{headers:{"content-type":"text/event-stream"}});
for (const newline of ["\n","\r\n","\r"]) test(`incremental UTF8, CR/LF and comments ${JSON.stringify(newline)}`,()=>{
 const parser=new EventDecoder(), bytes=enc.encode(`: heartbeat${newline}${newline}`+frame(event(1),newline));
 const out=[]; for(const byte of bytes) out.push(...parser.push(Uint8Array.of(byte)));
 // A CR at a chunk boundary waits for the following byte to disambiguate CRLF.
 if(newline==="\r")out.push(...parser.push(enc.encode(": heartbeat\r\r")));
 assert.deepEqual(out,[event(1)]);
});
test("multiline data fields and optional space",()=>{
 const parser=new EventDecoder();assert.deepEqual(parser.push(enc.encode('data:{"id":1,\ndata: "kind":"assistant",\ndata:"data":{"text":"合成"}}\n\n')),[{id:1,kind:"assistant",data:{text:"合成"}}]);
});
test("replays are deduplicated using the last accepted ID",()=>{
 const parser=new EventDecoder(2);assert.deepEqual(parser.push(enc.encode(frame(event(2))+frame(event(3))+frame(event(3)))),[event(3)]);
});
test("unterminated frame is not interpreted as completed output",()=>assert.deepEqual(new EventDecoder().push(enc.encode(frame(event(1)).slice(0,-1))),[]));
test("bounded frames reject both long data and heartbeat accumulation",()=>{
 assert.throws(()=>new EventDecoder().push(enc.encode("x".repeat(262145))));
 assert.throws(()=>new EventDecoder().push(enc.encode(": "+"x".repeat(262144)+"\n")));
});
for(const value of [{id:0,kind:"state",data:{}},{id:1,kind:"state",data:[]},{id:"1",kind:"state",data:{}}]) test(`invalid event is refused ${JSON.stringify(value)}`,()=>assert.throws(()=>new EventDecoder().push(enc.encode(frame(value)))));
test("malformed event content never escapes in error text",()=>assert.throws(()=>new EventDecoder().push(enc.encode("data: SECRET-RAW-RESPONSE\n\n")),e=>!e.message.includes("SECRET")));
test("idempotent event merge",()=>{const r=run("RUNNING",[event(1)]);assert.equal(applyEvent(r,event(1)),r);assert.equal(applyEvent(r,{id:2,kind:"state",data:{status:"STOPPED"}}).status,"STOPPED");});
test("synchronous mutation latch rejects double click in same tick",()=>{const lock=createLatch();assert.equal(lock.enter(),true);assert.equal(lock.enter(),false);lock.leave();assert.equal(lock.enter(),true);});
test("HTML 401 invalidates login BEFORE JSON parsing",async()=>{
 let expired=0;await assert.rejects(requestAgent("/runs/r","synthetic",undefined,undefined,{fetcher:async()=>new Response("<html>PRIVATE</html>",{status:401}),onUnauthorized:()=>expired++}),e=>e.status===401&&!e.message.includes("PRIVATE"));assert.equal(expired,1);
});
test("failed mutations are never retried by HTTP helper",async()=>{
 let calls=0;await assert.rejects(requestAgent("/runs/r/confirm","synthetic",{},undefined,{fetcher:async()=>{calls++;throw new TypeError("NetworkError");}}));assert.equal(calls,1);
});
test("mismatched run snapshots fail closed",()=>assert.throws(()=>runValue(run(),"other")));
const options = (extra={})=>({signal:new AbortController().signal,onEvent(){},onSnapshot(){},onConnection(){},sleep:async()=>{},...extra});
test("early EOF reads persisted state then reconnects using cursor; no mutation",async()=>{
 const calls=[],events=[],states=[];let streams=0;
 await followAgentRun("r","synthetic",options({onEvent:e=>events.push(e),onConnection:s=>states.push(s),fetcher:async(url,init)=>{
  calls.push([url,init.method||"GET"]);
  if(url.includes("/events?")){streams++;return response(streams===1?frame(event(1)):frame(event(1))+frame(event(2)));}
  return Response.json(run(streams===1?"RUNNING":"COMPLETED",streams===1?[event(1)]:[event(1),event(2)]));
 }}));
 assert.deepEqual(events,[event(1),event(2)]);assert.equal(calls[2][0],"/api/agent/runs/r/events?after=1");assert.ok(calls.every(x=>x[1]==="GET"));assert.equal(states.at(-1),"idle");
});
test("persistent disconnect exhausts bounded budget and exposes paused state",async()=>{
 let streams=0;const states=[];await followAgentRun("r","synthetic",options({onConnection:s=>states.push(s),fetcher:async url=>{if(url.includes("/events?")){streams++;throw new TypeError("offline");}return Response.json(run());}}));
 assert.equal(streams,3);assert.equal(states.at(-1),"paused");
});
test("stream non-JSON 401 stops immediately without retries or snapshot",async()=>{
 let calls=0,expired=0;await followAgentRun("r","synthetic",options({onUnauthorized:()=>expired++,fetcher:async()=>{calls++;return new Response("not-json",{status:401});}}));assert.equal(calls,1);assert.equal(expired,1);
});
test("unmount abort cancels reader without late events or snapshots",async()=>{
 const abort=new AbortController();let late=0,cancelled=false;
 const stream=new ReadableStream({start(){},cancel(){cancelled=true;}});
 const promise=followAgentRun("r","synthetic",options({signal:abort.signal,onEvent:()=>late++,onSnapshot:()=>late++,fetcher:async()=>new Response(stream,{headers:{"content-type":"text/event-stream"}})}));
 await new Promise(resolve=>setTimeout(resolve,5));abort.abort();await promise;assert.equal(late,0);assert.equal(cancelled,true);
});
test("idle stream is bounded and recovers terminal server state",async()=>{
 let cancelled=false,final;await followAgentRun("r","synthetic",options({idleMs:10,onSnapshot:r=>final=r,fetcher:async url=>url.includes("/events?")?new Response(new ReadableStream({cancel(){cancelled=true;}}),{headers:{"content-type":"text/event-stream"}}):Response.json(run("STOPPED"))}));assert.equal(cancelled,true);assert.equal(final.status,"STOPPED");
});

test("unknown persisted status cannot masquerade as a terminal state",()=>assert.throws(()=>runValue(run("NEW_UNKNOWN"),"r")));
test("unknown state event is refused",()=>assert.throws(()=>new EventDecoder().push(enc.encode(frame({id:1,kind:"state",data:{status:"DONE_TRUST_ME"}})))));

// M1.6 follow-up regressions: evidence must not move backwards across async reads.
test("late historical state cannot undo a newer terminal event",()=>{
 const stopped={id:4,kind:"state",data:{status:"STOPPED"}};
 const merged=applyEvent(run("STOPPED",[event(1),stopped]),{id:2,kind:"state",data:{status:"RUNNING"}});
 assert.equal(merged.status,"STOPPED");assert.deepEqual(merged.events.map(e=>e.id),[1,2,4]);
});
for(const ids of [[2,1],[1,1]]) test(`snapshot event IDs must strictly increase: ${ids}`,()=>{
 assert.throws(()=>runValue(run("RUNNING",ids.map(id=>event(id))),"r"));
});
test("aborted HTTP response cannot expire a newer login",async()=>{
 const abort=new AbortController();let expired=0;
 await assert.rejects(requestAgent("/runs/r","synthetic",undefined,"GET",{
  signal:abort.signal,onUnauthorized:()=>expired++,fetcher:async()=>{abort.abort();return new Response("expired",{status:401});}
 }),e=>e.name==="AbortError");
 assert.equal(expired,0);
});
test("abort while parsing a snapshot does not deliver obsolete data",async()=>{
 const abort=new AbortController();
 await assert.rejects(requestAgent("/runs/r","synthetic",undefined,"GET",{
  signal:abort.signal,fetcher:async()=>({ok:true,status:200,json:async()=>{abort.abort();return run();}})
 }),e=>e.name==="AbortError");
});
test("canceled subscription ignores a delayed unauthorized response",async()=>{
 const abort=new AbortController();let expired=0,snapshots=0;
 await followAgentRun("r","synthetic",options({signal:abort.signal,onUnauthorized:()=>expired++,onSnapshot:()=>snapshots++,
  fetcher:async()=>{abort.abort();return new Response("expired",{status:401});}
 }));assert.equal(expired,0);assert.equal(snapshots,0);
});
test("stale snapshot cannot erase streamed events or claim completion",async()=>{
 let streams=0;const snapshots=[],urls=[];
 await followAgentRun("r","synthetic",options({onSnapshot:r=>snapshots.push(r),fetcher:async url=>{
  urls.push(url);
  if(url.includes("/events?")){streams++;return response(frame(event(2)));}
  return Response.json(streams===1?run("COMPLETED",[event(1)]):run("COMPLETED",[event(1),event(2)]));
 }}));
 assert.equal(streams,2);assert.equal(snapshots.length,1);assert.equal(snapshots[0].events.at(-1).id,2);
 assert.equal(urls[2],"/api/agent/runs/r/events?after=2");
});
test("perpetually stale snapshots pause without replacing received progress",async()=>{
 const snapshots=[],states=[];let streams=0;
 await followAgentRun("r","synthetic",options({cursor:3,onSnapshot:r=>snapshots.push(r),onConnection:s=>states.push(s),fetcher:async url=>{
  if(url.includes("/events?")){streams++;return response(": heartbeat\n\n");}
  return Response.json(run("COMPLETED",[event(1)]));
 }}));assert.equal(streams,3);assert.equal(snapshots.length,0);assert.equal(states.at(-1),"paused");
});

test("configured SSE read-only recovery calls host bounded reader, not full /runs GET",async()=>{
  let readerCalls=0; const urls=[];const got=[];
  const bounded=run("COMPLETED", [event(1), {id:2,kind:"state",data:{status:"COMPLETED"}}]);
  await followAgentRun("r","synthetic",options({
    onSnapshot: value => got.push(value),
    fetcher: async url => {
      urls.push(url);
      if(url.includes("/events?")) return response(frame(event(1))+frame({id:2,kind:"state",data:{status:"COMPLETED"}}));
      throw new Error("Unbounded run endpoint was called");
    },
    readSnapshot: async (id,authorization,signal) => {
      readerCalls++;assert.equal(id,"r");assert.equal(authorization,"synthetic");
      assert.equal(signal.aborted,false);return bounded;
    }
  }));
  assert.equal(readerCalls,1);assert.equal(got.length,1);
  assert.deepEqual(got[0],bounded);
  assert.deepEqual(urls,["/api/agent/runs/r/events?after=0"]);
});
test("bounded reader failure cannot replace streamed events or falsely end a run",async()=>{
  let readerCalls=0;const states=[];
  await followAgentRun("r","synthetic",options({
    cursor:5,onConnection:s=>states.push(s),
    fetcher:async url => {
      assert.ok(url.includes("/events?"));
      return response(": heartbeat\\n\\n");
    },
    readSnapshot:async()=>{readerCalls++;throw new Error("History exceeds safe budget");},
  }));
  assert.equal(readerCalls,3);
  assert.equal(states.at(-1),"paused");
});

test("explicit 429 admission refusal never retries a model run or echoes request data",async()=>{
 let calls=0;
 await assert.rejects(requestAgent("/sessions/s/runs","synthetic",{message:"PRIVATE_USER_INPUT"},undefined,{
  fetcher:async()=>{calls++;return Response.json({detail:"PRIVATE_BACKEND_BODY"},{status:429});}
 }),e=>e instanceof AgentHttpError && e.status===429 &&
  !e.message.includes("PRIVATE_BACKEND_BODY") && !e.message.includes("PRIVATE_USER_INPUT"));
 assert.equal(calls,1);
});

test("execution details keep unknown usage distinct from free calls and reject malformed trace labels", async () => {
  const {executionMetrics} = await import("../src/agentMetrics.ts");
  const usage = {id:1,kind:"usage",data:{usage_known:true,reported_tokens:120,reference_cost_micros_cny:800,price_basis:"flash-peak-uncached-20261212"}};
  assert.equal(executionMetrics([usage]).cost, 0.0008);
  const m = executionMetrics([usage,{id:2,kind:"usage",data:{usage_known:false}},{id:3,kind:"state",data:{run_ms:123,trace_id:"invalid"}}]);
  assert.deepEqual([m.duration,m.tokens,m.unknown,m.cost,m.trace], [123,120,1,null,null]);
});

test("the offline test engine never counts as a model call", async () => {
  const {executionMetrics} = await import("../src/agentMetrics.ts");
  const m = executionMetrics([{id:1,kind:"usage",data:{provider:"fixture",usage_known:false}}]);
  assert.deepEqual([m.fixtureCalls,m.attempts,m.unknown,m.tokens,m.cost], [1,0,0,null,null]);
});

test("only the configured explicit test fixture may opt into the supervisor payload", async () => {
  const {supervisorMode} = await import("../src/supervisorTrace.ts");
  const fixture = {id: "fixture", configured: true, test: true};
  for (const provider of [undefined, {id:"fixture",configured:true}, {...fixture,test:false},
    {...fixture,configured:false}, {...fixture,id:"other"}, {...fixture,test:"true"}]) {
    assert.deepEqual(supervisorMode(provider, true), {available:false, enabled:false, payload:{}});
  }
  assert.deepEqual(supervisorMode(fixture, false), {available:true, enabled:false, payload:{}});
  assert.deepEqual(supervisorMode(fixture, true), {available:true, enabled:true, payload:{supervisor:true}});
});

const supervisor = (id, role, phase, fields = {}) => ({
  id, kind:"supervisor", data:{role,phase,elapsed_ms:10 * id,...fields},
});

test("the same ordered parent trace survives duplicate SSE and late history hydration", async () => {
  const {supervisorTrace} = await import("../src/supervisorTrace.ts");
  const events = [
    supervisor(1, "parent", "plan", {branch:"parallel_then_dependent",roles:["order","policy","product"]}),
    supervisor(2, "order", "started"), supervisor(3, "policy", "started"),
    supervisor(4, "order", "completed"), supervisor(5, "product", "started", {depends_on:["order"]}),
    supervisor(6, "policy", "completed"), supervisor(7, "product", "completed"),
    supervisor(8, "parent", "merged", {tool_calls:6,policy_searches:1,replans:0,outcome:"explain_and_recommend"}),
  ];
  const partial = supervisorTrace(events.slice(0, 3), true);
  assert.deepEqual(partial.lanes.map(r => r.status), ["执行中", "执行中", "待执行"]);
  const terminal = {id:9,kind:"state",data:{status:"COMPLETED"}};
  const recovered = [events[0],...events.slice(2),terminal,events[1],events[1]].reduce(applyEvent,run());
  const trace = supervisorTrace(recovered.events, false);
  assert.deepEqual(trace, supervisorTrace([...events,terminal], false));
  assert.equal(trace.steps.length, 8);
  assert.deepEqual(trace.lanes.map(r=>r.status), ["已完成","已完成","已完成"]);
  assert.deepEqual(trace.lanes[2].depends, ["订单核实"]);
  assert.deepEqual([trace.last.calls,trace.last.searches,trace.last.replans,trace.last.elapsed],[6,1,0,80]);
  assert.equal(trace.last.outcome, "说明售后流程并推荐商品");
});

test("direct routing, blocked tasks, retry and stopped runs cannot invent completed roles", async () => {
  const {supervisorTrace} = await import("../src/supervisorTrace.ts");
  assert.equal(supervisorTrace([event(1),{id:2,kind:"context",data:{phase:"plan",role:"parent"}}], false),null);
  const direct = supervisorTrace([supervisor(1,"parent","plan",{branch:"direct"})], false);
  assert.deepEqual(direct.lanes, []);
  assert.equal(direct.branch, "单任务直达");
  const failure = supervisorTrace([
    supervisor(1,"parent","plan",{roles:["order","product","policy"]}),
    supervisor(2,"order","started"), supervisor(3,"product","blocked",{gaps:["unique_item"]}),
    supervisor(4,"policy","retry"), supervisor(5,"policy","failed",{gaps:["effective_policy"]}),
  ],false);
  assert.deepEqual(failure.lanes.map(l=>l.status),["未完成","失败","受阻"]);
  assert.equal(failure.steps[3].label, "重试");
  assert.deepEqual(failure.steps[4].gaps,["缺少有效政策依据"]);
});

test("supervisor receipts expose only known labels and nonnegative safe integers", async () => {
  const {supervisorTrace} = await import("../src/supervisorTrace.ts");
  const trace = supervisorTrace([
    supervisor(1, "__proto__", "started"), supervisor(2, "order", "constructor"),
    supervisor(3, ["order"], "started"), supervisor(4, "parent", "PRIVATE"),
    supervisor(5, "parent", "merged", {
      branch:"__proto__", roles:["toString","PRIVATE","product","product"],
      gaps:["constructor","PRIVATE","capacity_ml"], depends_on:[["order"],"PRIVATE"],
      outcome:"PRIVATE", raw_message:"PRIVATE", tool_calls:-1, policy_searches:1.25,
      elapsed_ms:Number.MAX_SAFE_INTEGER + 1, replans:"1",
    }),
  ],false);
  assert.equal(trace.steps.length, 1);
  assert.deepEqual(trace.last.roles,["product"]);
  assert.deepEqual(trace.last.gaps,["缺少容量"]);
  assert.deepEqual(trace.last.depends,[]);
  assert.equal(trace.last.branch,null);
  assert.equal(trace.last.outcome,null);
  assert.deepEqual([trace.last.elapsed,trace.last.calls,trace.last.searches,trace.last.replans],Array(4).fill(undefined));
  assert.doesNotMatch(JSON.stringify(trace),/PRIVATE|constructor|__proto__|toString/);
});

const policyPlan = supervisor(1, "parent", "plan", {roles:["order","policy"]});
const delegation = (id, state, fields = {}) => ({
  id, kind:"delegation", data:{protocol:"a2a/1.0", state, elapsed_ms:id * 10, ...fields},
});

test("basket review uses server receipts only, including a host-only run with a delegated search plan", async () => {
  const {supervisorMode, supervisorTrace} = await import("../src/supervisorTrace.ts");
  const fixture = {id:"fixture", configured:true, test:true};
  for (const branch of ["basket_single", "basket_fixed", "basket_on_demand"]) {
    assert.deepEqual(supervisorMode(fixture, true, branch).payload, {supervisor:true});
  }
  const events = [
    supervisor(1, "parent", "plan", {branch:"basket_single"}),
    delegation(2, "accepted"),
    supervisor(3, "parent", "merged", {branch:"basket_single", outcome:"reviewed", tool_calls:2}),
  ];
  const trace = supervisorTrace(events, false);
  assert.equal(trace.branch, "仅系统核验");
  assert.deepEqual(trace.lanes, []);
  assert.equal(trace.delegation.label, "已采用远端方案");
  assert.equal(trace.last.outcome, "核验完成");
  assert.equal(trace.last.calls, 2);
});

test("basket role advice stays separate from the final result and survives SSE replay", async () => {
  const {supervisorTrace} = await import("../src/supervisorTrace.ts");
  const step = (id, role, phase, extra) => supervisor(id, role, phase, {branch:"basket_fixed", ...extra});
  const events = [
    step(1, "parent", "plan"),
    step(2, "candidate", "started"), step(3, "candidate", "completed"),
    step(4, "budget", "started"), step(5, "budget", "blocked"),
    step(6, "policy", "started"), step(7, "policy", "completed"),
    step(8, "parent", "merged", {outcome:"partial"}),
  ];
  const interrupted = events.slice(0,4);
  assert.equal(supervisorTrace(interrupted, true).lanes[1].status, "执行中");
  assert.equal(supervisorTrace(interrupted, false).lanes[1].status, "未完成");
  const replay = [...events.slice(1), events[0], events[2]].reduce(applyEvent,run());
  const trace = supervisorTrace(replay.events, false);
  assert.deepEqual(trace, supervisorTrace(events, false));
  assert.equal(trace.branch, "固定分工核验");
  assert.deepEqual(trace.lanes.map(l => [l.name,l.status]), [
    ["规格筛选","已完成"], ["预算核算","建议未采用"], ["政策冲突检查","已完成"],
  ]);
  assert.equal(trace.last.outcome, "部分完成");
});

test("on-demand basket review shows only invoked roles and known labels", async () => {
  const {supervisorTrace} = await import("../src/supervisorTrace.ts");
  const branch = "basket_on_demand";
  const trace = supervisorTrace([
    supervisor(1, "parent", "plan", {branch}),
    supervisor(2, "budget", "started", {branch, skill_version:"PRIVATE"}),
    supervisor(3, "candidate", ["completed"], {branch}),
    supervisor(4, "toString", "completed", {branch}),
    supervisor(5, "budget", "completed", {branch, message:"PRIVATE", reply:{raw:"PRIVATE"}}),
    supervisor(6, "parent", "merged", {branch:"basket_PRIVATE", outcome:"PRIVATE"}),
  ], false);
  assert.equal(trace.branch, "按需分工核验");
  assert.deepEqual(trace.lanes.map(l => l.role), ["budget"]);
  assert.equal(trace.last.outcome, null);
  assert.equal(trace.last.branch, null);
  assert.doesNotMatch(JSON.stringify(trace), /PRIVATE|toString/);
});

test("local shopping can display only product basket checks, with no policy delegation or mode controls", async () => {
  const {runSupervisorTrace, supervisorMode} = await import("../src/supervisorTrace.ts");
  assert.deepEqual(supervisorMode({ id:"local_shop", configured:true, test:false }, true, "react"),
    { available:false, enabled:false, payload:{} });
  const branch = "basket_fixed";
  const events = [
    supervisor(1, "parent", "plan", {branch, roles:["policy","order"]}),
    supervisor(2, "candidate", "completed", {branch}),
    supervisor(3, "budget", "completed", {branch}),
    supervisor(4, "policy", "completed", {branch}),
    delegation(5, "accepted"), supervisor(6, "product", "completed", {branch:"direct"}),
    supervisor(7, "parent", "merged", {branch, outcome:"reviewed"}),
  ];
  const trace = runSupervisorTrace({...run("COMPLETED", events),provider:"local_shop"}, false);
  assert.deepEqual(trace.steps.map(s => s.id), [1,2,3,7]);
  assert.deepEqual(trace.lanes.map(l => l.role), ["candidate","budget"]);
  assert.equal(trace.delegation, null);
  assert.equal(runSupervisorTrace({...run("COMPLETED", events),provider:"custom"}, false), null);
});

test("A2A planning is separate from policy verification and does not create a supervisor run", async () => {
  const {supervisorTrace} = await import("../src/supervisorTrace.ts");
  const request = delegation(2,"requested");
  const working = delegation(3,"working");
  const accepted = delegation(4,"accepted");
  assert.equal(supervisorTrace([request,working,accepted], false), null);
  assert.equal(supervisorTrace([policyPlan], true).delegation, null);
  assert.equal(supervisorTrace([policyPlan,request], true).delegation.label, "已发起委派");
  const active = supervisorTrace([policyPlan,request,working], true);
  assert.equal(active.delegation.label, "远端规划中");
  assert.equal(supervisorTrace([policyPlan,working], false).delegation.label, "未完成");
  const hydrated = [policyPlan,accepted,working,request,accepted].reduce(applyEvent,run());
  const trace = supervisorTrace(hydrated.events, true);
  assert.deepEqual(trace.delegation, {state:"accepted",label:"已采用远端方案",elapsed:40,reason:null});
  assert.equal(trace.lanes.find(l => l.role === "policy").status, "待执行");
  assert.equal(trace.steps.length, 1);
});

test("A2A fallback or unavailable state is final even if a remote result arrives late", async () => {
  const {supervisorTrace} = await import("../src/supervisorTrace.ts");
  const fallback = delegation(4,"fallback",{reason:"timeout"});
  const trace = supervisorTrace([policyPlan,delegation(2,"requested"),fallback,delegation(5,"accepted")], false);
  assert.deepEqual(trace.delegation, {state:"fallback",label:"已切换到本地方案",elapsed:40,reason:"等待超时"});
  const stopped = supervisorTrace([policyPlan,delegation(3,"unavailable",{reason:"budget"})], false);
  assert.equal(stopped.delegation.label, "未取得检索方案");
  assert.equal(stopped.delegation.reason, "剩余预算不足");
});

test("A2A receipts render only fixed labels and valid timing, never service-supplied strings", async () => {
  const {supervisorTrace} = await import("../src/supervisorTrace.ts");
  const ignored = [delegation(2,"constructor"), delegation(3,"accepted",{protocol:"PRIVATE"}),
    delegation(4,["working"]), {id:5,kind:"context",data:delegation(5,"accepted").data}];
  assert.equal(supervisorTrace([policyPlan,...ignored], false).delegation, null);
  for (const reason of ["PRIVATE","toString","__proto__",["invalid"]]) {
    const receipt = delegation(6,"fallback",{reason,task_id:"PRIVATE",url:"PRIVATE",input:"PRIVATE",elapsed_ms:"PRIVATE"});
    const trace = supervisorTrace([policyPlan,receipt], false);
    assert.deepEqual(trace.delegation,{state:"fallback",label:"已切换到本地方案",reason:null,elapsed:undefined});
    assert.doesNotMatch(JSON.stringify(trace),/PRIVATE|toString|__proto__/);
  }
});

test("strategy applies only to enabled fixture requests and receipts survive history", async () => {
  const {supervisorMode, supervisorTrace} = await import("../src/supervisorTrace.ts");
  const provider = {id:"fixture",configured:true,test:true};
  assert.deepEqual(supervisorMode(provider,true,"react").payload,{supervisor:true,strategy:"react"});
  assert.deepEqual(supervisorMode(provider,false,"react").payload,{});
  assert.deepEqual(supervisorMode({...provider,id:"custom"},true,"plan_execute").payload,{});
  const plan = (id,batches) => ({id, kind:"harness", data:{phase:"plan",strategy:"react",batches,source:"fixture",raw:"PRIVATE"}});
  const trace = supervisorTrace([policyPlan,plan(2,[["order"]]),plan(3,[["policy"]]),
      plan(4,[["product"]]),plan(5,[["PRIVATE"]]), plan(6,[["constructor"]])], false);
  assert.equal(trace.strategy,"ReAct 逐步决策");
  assert.deepEqual(trace.decisions.map(d=>d.label),["订单核实","政策核验","商品筛选"]);
  assert.doesNotMatch(JSON.stringify(trace),/PRIVATE|constructor/);
});

test("M5.2 memory and token receipts use checked counters, never raw context", async () => {
  const {contextReceipt} = await import("../src/contextReceipt.ts");
  const data = {strategy:"layered", estimated_tokens:1300, budget_tokens:6000, history_messages:2,
    topic_summary:true, shopping_memory:{scene_applied:true, recalled:1, material:"PRIVATE"}};
  assert.match(contextReceipt(data),/1,300.*6,000.*话题摘要.*场景/);
  assert.doesNotMatch(contextReceipt(data),/PRIVATE/);
  assert.equal(contextReceipt({...data,estimated_tokens:7000}),"");
  assert.equal(contextReceipt({...data,estimated_tokens:-1}),"");
  assert.equal(contextReceipt({}),"");
  assert.match(contextReceipt({...data,shopping_memory:{fallback:true}}),/结构化/);
});

test("M5.6 local provider forces read-only scheduling and displays model events", async () => {
  const {supervisorMode,supervisorTrace}=await import("../src/supervisorTrace.ts");
  const local={id:"local_qwen",configured:true,test:false};
  assert.deepEqual(supervisorMode(local,false,"fixed").payload,{supervisor:true,strategy:"plan_execute"});
  assert.deepEqual(supervisorMode(local,true,"react").payload,{supervisor:true,strategy:"react"});
  assert.equal(supervisorMode({...local,configured:false},true).enabled,false);
  const data={source:"model",phase:"plan",strategy:"react",batches:[["order"]],reasoning:"PRIVATE"};
  const trace=supervisorTrace([policyPlan,{id:22,kind:"harness",data}],false);
  assert.equal(trace.decisions[0].label,"订单核实");
  assert.doesNotMatch(JSON.stringify(trace),/PRIVATE/);
});

test("local shopping displays a bounded route, never model text",async()=>{
 const {shoppingLabel}=await import("../src/supervisorTrace.ts");
 assert.equal(shoppingLabel([{kind:"shopping",data:{route:"resume"}}]),"恢复选品并重新核验");
 assert.equal(shoppingLabel([{kind:"shopping",data:{route:"PRIVATE"}}]),"只读选购");
});

test("M5.12 catalogue recall and constraints do not imply model inference", async () => {
  const {shoppingLabel} = await import("../src/supervisorTrace.ts");
  const label = route => shoppingLabel([{kind: "shopping", data: {route}}]);
  assert.equal(label("semantic"), "商品语义召回");
  assert.equal(label("constraints"), "按选购条件核验");
  assert.equal(label("model"), "本机 Qwen 选购");
  assert.equal(label("unknown"), "只读选购");
});

test("M61 only displays known verification outcomes on replay", async () => {
 const {constraintLabel}=await import("../src/supervisorTrace.ts");
 for (const [outcome,label] of Object.entries({match:"已核对所选规格、库存和标价",conflict:"商品条件冲突",over_budget:"标价超出预算",unknown:"条件或商品信息待核实",other:""}))
   assert.equal(constraintLabel({kind:"constraint_check",data:{outcome,reason_code:"PRIVATE"}}),label);
 assert.equal(constraintLabel({kind:"shopping",data:{outcome:"match"}}),"");
});

for (const state of ["STOPPING", "CONFIRMING", "STOPPED", "COMPLETED"]) {
  test("M63 replay from cursor zero cannot reopen confirmation during " + state, () => {
    const initial = run(state);
    const received = [
      { id: 1, kind: "state", data: { status: "RUNNING" } },
      { id: 2, kind: "state", data: { status: "WAITING_CONFIRMATION" } },
    ].reduce(applyEvent, initial);
    assert.equal(received.status, state);
    assert.equal(received.events.length, 2);
    if (state === "STOPPING" || state === "CONFIRMING")
      assert.equal(applyEvent(received, { id: 3, kind: "state", data: { status: "UNCERTAIN" } }).status, "UNCERTAIN");
  });
}

const task = (id, status, extra = {}) => ({
  id, kind: "task_progress",
  data: { status, goal_version: 3, step: 5, message: "PRIVATE", task_id: "PRIVATE", ...extra },
});

test("M63 public task progress is independent of successful turn completion", async () => {
  const { taskSummary } = await import("../src/supervisorTrace.ts");
  for (const [status, label] of Object.entries({
    waiting: "等待用户", resumed: "已恢复", cancelled: "已取消",
    active: "进行中", completed: "任务已完成", clarify: "待补充条件",
    reconfirm: "需重新确认", review: "待核账",
  })) {
    const summary = taskSummary(run(status === "reconfirm" ? "STOPPED" :
      status === "review" ? "UNCERTAIN" : "COMPLETED", [task(3, status)]));
    assert.equal(summary.label, label);
    assert.equal(summary.goalVersion, 3);
    assert.equal(summary.step, 5);
    assert.doesNotMatch(JSON.stringify(summary), /PRIVATE/);
  }
});

test("M63 replay keeps the latest valid task receipt without exposing unknown fields", async () => {
  const { taskSummary } = await import("../src/supervisorTrace.ts");
  const cancelled = task(4, "cancelled", { goal_version: "PRIVATE", step: -1 });
  const merged = [cancelled, task(1, "active"), task(2, "waiting"), task(3, "resumed"), cancelled].reduce(applyEvent, run("COMPLETED"));
  const summary = taskSummary(merged);
  assert.equal(summary.label, "已取消");
  assert.equal(summary.step, undefined);
  assert.equal(summary.goalVersion, undefined);
  assert.doesNotMatch(JSON.stringify(summary), /PRIVATE/);
  for (const status of ["constructor", "PRIVATE", "__proto__", ["waiting"]])
    assert.equal(taskSummary(run("COMPLETED", [task(1, status)])), null);
  assert.equal(taskSummary(run("COMPLETED", [event(1)])), null);
  assert.equal(taskSummary(run("STOPPED", [task(1, "completed")])), null);
  assert.equal(taskSummary(run("FAILED", [task(1, "resumed")])), null);
});

test("M63 only the latest complete preview may be confirmed, never a cancelled or uncertain operation", async () => {
  const { confirmationPreview } = await import("../src/supervisorTrace.ts");
  const preview = { id: 1, kind: "preview", data: { id: "synthetic", confirmationToken: "synthetic-only" } };
  const fresh = { ...preview, id: 2, data: { id: "new", confirmationToken: "new-synthetic-only" } };
  const pending = run("WAITING_CONFIRMATION", [preview, fresh]);
  assert.equal(confirmationPreview(pending), fresh.id);
  assert.equal(confirmationPreview({ ...pending, events_complete: false }), undefined);
  for (const status of ["UNCERTAIN", "CONFIRMING", "STOPPING", "STOPPED", "COMPLETED"])
    assert.equal(confirmationPreview({ ...pending, status }), undefined);
  for (const blocker of [
    task(3, "review"), task(3, "reconfirm"), task(3, "cancelled"),
    { id: 3, kind: "operation", data: { case_id: 501 } },
    { id: 3, kind: "error", data: { display_only: true, corrupt: true } },
  ]) assert.equal(confirmationPreview(run("WAITING_CONFIRMATION", [preview, blocker])), undefined);
  for (const field of [{ expired: true }, { policy_changed: true }, { confirmationToken: null }])
    assert.equal(confirmationPreview(run("WAITING_CONFIRMATION", [{ ...preview, data: { ...preview.data, ...field } }])), undefined);
});

test("M63 reconciliation supersedes the earlier review badge once a receipt is available", async () => {
  const { taskSummary } = await import("../src/supervisorTrace.ts");
  assert.equal(taskSummary(run("UNCERTAIN", [])).label, "待核账");
  const pending = task(1, "review");
  assert.equal(taskSummary(run("COMPLETED", [pending, { id: 2, kind: "operation", data: { case_id: 501 } }])), null);
  assert.equal(taskSummary(run("STOPPED", [pending, task(2, "reconfirm")])).label, "需重新确认");
});

test("M63 verified pending operations restore explicit confirmation after review", async () => {
  const { taskSummary, confirmationPreview } = await import("../src/supervisorTrace.ts");
  const preview = { id: 1, kind: "preview", data: { id: "synthetic", confirmationToken: "synthetic-only" } };
  const pending = [
    preview, task(2, "review"),
    { id: 3, kind: "state", data: { status: "UNCERTAIN" } },
    { id: 4, kind: "state", data: { status: "WAITING_CONFIRMATION" } },
  ];
  const verified = run("WAITING_CONFIRMATION", pending);
  assert.equal(taskSummary(verified), null);
  assert.equal(confirmationPreview(verified), preview.id);
  assert.equal(confirmationPreview({ ...verified, events_complete: false }), undefined);
  const uncertainAgain = run("WAITING_CONFIRMATION", [...pending, task(5, "review")]);
  assert.equal(taskSummary(uncertainAgain).label, "待核账");
  assert.equal(confirmationPreview(uncertainAgain), undefined);
});

test("M63 a new waiting state never clears reconfirmation or other hard blocks", async () => {
  const { taskSummary, confirmationPreview } = await import("../src/supervisorTrace.ts");
  const preview = { id: 1, kind: "preview", data: { id: "synthetic", confirmationToken: "synthetic-only" } };
  const waiting = { id: 4, kind: "state", data: { status: "WAITING_CONFIRMATION" } };
  for (const blocker of [
    task(3, "reconfirm"), task(3, "cancelled"),
    { id: 3, kind: "operation", data: { case_id: 501 } },
    { id: 3, kind: "error", data: { display_only: true } },
  ]) {
    const verified = run("WAITING_CONFIRMATION", [preview, task(2, "review"), blocker, waiting]);
    assert.equal(confirmationPreview(verified), undefined);
    if (blocker.data.status === "reconfirm") assert.equal(taskSummary(verified).label, "需重新确认");
  }
});

for (const status of ["CONFIRMING", "STOPPING"]) {
  test("M63 incomplete " + status + " cannot reopen an earlier review cycle between SSE frames", async () => {
    const { confirmationPreview } = await import("../src/supervisorTrace.ts");
    const state = (id, status) => ({ id, kind: "state", data: { status } });
    const history = [
      state(1, "RUNNING"),
      { id: 2, kind: "preview", data: { id: "synthetic", confirmationToken: "synthetic-only" } },
      state(3, "WAITING_CONFIRMATION"), state(4, "CONFIRMING"), task(5, "review"),
      state(6, "UNCERTAIN"), state(7, "WAITING_CONFIRMATION"), state(8, "CONFIRMING"),
    ];
    let current = { ...run(status), events_complete: false };
    for (const entry of history) {
      current = applyEvent(current, entry);
      assert.equal(current.status, status, "intermediate event " + entry.id);
      assert.equal(confirmationPreview(current), undefined);
    }
  });
}
