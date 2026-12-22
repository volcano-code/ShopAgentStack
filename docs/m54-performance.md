# M5.4　性能、可靠性与 AgentOps

[并发驱动](../tools/shop_e2e/m54_load.py) · [故障演练](../tools/shop_e2e/m54_faults.py) · [消息重投](../tools/shop_e2e/m54_refund.py) · [验收判据](../tools/shop_observability/m54.py) · [离线看板](../tools/shop_observability/m54_report.py) · [追踪核查](../tools/shop_e2e/traces.py)

本阶段关注一个用户可感知的问题。Agent 已经持久化答复，客户端还需要多久才能收到完整的 SSE 流？默认路径每 500 ms 轮询一次。候选路径借助当前进程中的后台任务，在任务结束时提前结束等待。它仍从 SQLite 读取事件、检查所有权、按游标补齐尾页。等待超时或浏览器断开都不取消后台任务。只有显式停止才会取消任务。

## 指标边界

运行终态包含 run_ms 和可选 ops。调度等待从成功准入后开始，到后台协程开始执行为止，不包括登录、鉴权与准入数据库事务。工具、模型、规划与政策检索分别累计耗时，单位为毫秒。检索为 search_policies 客户端往返时间，包含在工具内。动态策略的规划时间包括调用 next_batch，可能与模型阶段重叠。未进入的阶段记 0，缺失测量保留空值。首事件从提交到首条 SSE 数据，可能只是排队通知。端到端从提交到流关闭。响应正文、业务参数、用户、订单、运行编号和凭据不作指标标签。

固定选购题使用确定性规划和真实本地业务工具。标签只取预定义策略、阶段、结果和错误分类。回退次数合计规划器 fallback 与政策检索明确返回的 degraded 标志。不能把规划器异常次数、工具异常次数与失败请求数相加。授权前不运行真实模型，不根据固定引擎估算推理费用。

启用内部追踪时，公网传入的追踪上下文仍由入口剥离。HTTP 请求下有 agent.run，agent.plan 与 tool.call 是同一运行的子节点。内部链路沿 tool.call → mcp.request → retrieval.search → commerce.call → commerce.request 抵达 Java。只读工具名称、策略与运行状态来自白名单。Trace ID 仅作请求关联，不作时序维度。使用项目的 [OTLP 配置](../deploy/observability/otel-collector.yaml) 和 [隔离追踪拓扑](../tools/shop_e2e/stack.py)，为 Agent、MCP 和 Portal 配置同一内部接收器。MCP 选择 shop_agent_stack.mcp_observed:app，仅 MCP 和 Portal 信任内部上游。测试全采样，常规环境默认关闭。

追踪检查可用协作模式 plan_execute 发送“查一下我的订单和售后条件”。取得本次 POST 的 x-trace-id 后，从内部后端读回该条 OTLP JSON，调用 `tools.shop_e2e.traces.verify(document, tid, "planning")`。它要求单根、无孤儿、无循环、同一运行的规划和连续检索链路，拒绝未知策略或额外私有字段。A2A 查询计划的请求、接受与回退由父运行的 delegation 事件记录，不声称有规划器进程内部跨度。

## 复现并发对照

Linux、Docker Compose、JDK 17、Maven、Node 24 和安装了 [Agent 依赖](../services/agent/requirements.lock) 的 Python 3.12 环境。使用新建的专用合成实例，名称以 m54- 开头。压测只能访问受当前检出管理的本机 127.0.0.1 端口，关闭代理和重定向。禁止使用真实账号、生产实例或公网服务。演练会保留合成订单、对话和测量记录，请预留足够磁盘空间。

```bash
python -m tools.shop_demo build
state=.local/m54-load
python -m tools.shop_demo init --state "$state" --port 18054 --retrieval bm25 --fixture --a2a --enable-seed-import
python -m tools.shop_demo up --state "$state"
python -m tools.shop_demo seed-preview --state "$state"
```

按 [导入和发布说明](m45-release.md)核对并确认本实例的 100 件商品和 96 份政策。压测期间暂停其他请求。正式实验约需 90 分钟，另有启动、切换、收尾与排空检查。每批使用新目录，保留失败批次。

```bash
run=$(mktemp -d)
python -B -m tools.shop_e2e.m54_load --state "$state" --level 4 --smoke --out "$run/smoke"
python -B -m tools.shop_e2e.m54_load --state "$state" --level 4 --out "$run/baseline"
```

以下切换仅针对本次的专用实例。覆盖文件在实验目录，不修改实例快照。重建 Agent 前确认前一批已排空。离开实验后恢复原配置。

```bash
project=$(python -c 'import json,sys;print(json.load(open(sys.argv[1]))["project"])' "$state/owner.json")
dc=(docker --context default compose --project-name "$project" --env-file "$state/.env" -f "$state/compose.json")
echo '{"services":{"agent":{"environment":{"SHOP_AGENT_STACK_SSE_WAKE":"true"}}}}' > "$run/wake.json"
(
  set -e
  trap '"${dc[@]}" up -d --wait --no-build --no-deps agent' EXIT
  "${dc[@]}" -f "$run/wake.json" up -d --wait --no-build --no-deps agent
  python -B -m tools.shop_e2e.m54_load --state "$state" --out "$run/candidate"
)
python -B -m tools.shop_observability.m54_report --baseline "$run/baseline" --candidate "$run/candidate" --drain "$run/candidate/drain.json" --out "$run/report.html"
python -m tools.shop_demo stop --state "$state"
```

每条并发通道独占合成客户与会话，收到完整流后发起下一次相同的 35 元以内水杯查询。全局同时最多 8 个活动任务，每账号最多 3 个，拒绝后等待 250 ms。并发档位为 1、4、8、16，每档 3 轮，每轮先预热 60 秒，再连续发起 300 秒，等待在途请求结束。吞吐分母包括收尾。429、传输错误、超时、取消、中断、事件异常和失败分列。接收后完成率按返回成功接收响应的请求计算。HTTP 未返回就超时的请求可能已入库，另用活动任务读回检查。正常终态不代表推荐语义正确。

以 4 并发三轮中最低的接收后完成率核对 99% 门槛。检查所有候选档位没有重复终态和无效事件，末批结束 60 秒后没有活动任务。取 4 并发三轮端到端 P95 的中位数，候选需比基线低至少 15%，且总完成数除以总测量秒数不下降。P95 纳入已接收的失败和超时。基线先跑、各档串行，机器负载与数据库增长会影响结论。统计单机观察值，不推断生产容量。

## 串行故障演练

另建专用 m54-vector 实例，使用 18055、hybrid、fixture、a2a 和合成导入。准备 [本地混合检索](m44-retrieval.md) 对应的模型权重和索引。只用公开固定版本的 BGE 检索模型。服务就绪、数据发布并索引完成后运行，每个场景单独执行。

```bash
state=.local/m54-vector
python -B -m tools.shop_e2e.m54_faults --state "$state" --scenario http --out "$run/http.ndjson"
python -B -m tools.shop_e2e.m54_faults --state "$state" --scenario milvus --out "$run/milvus.ndjson"
```

- SSE 在第一条数据后断开，以最后一个事件 ID 续读。合并后必须与同一用户的完整历史一致，事件 ID 严格递增，终态唯一。
- 停止规划器时核对本地回退、发布引用及恢复后的远端接受。暂停 MCP 两秒后取消任务，要求唯一 STOPPED，恢复后再次核对正常请求。暂停模拟的是工具服务整体无响应，可能发生在目录发现阶段。
- Milvus 不可用期间核对 BM25 回退与政策来源哈希，重启后验证混合检索。持续至少 1,800 秒，约每 30 秒检查健康、启动时间与重启次数，每十个采样间隔并在结束时实际查政策。故障脚本在 finally 中恢复指定服务再核对实例。若操作系统强制终止脚本，须先检查被暂停或停止的容器。
- 在同一专用实例中运行 [浏览器售后场景](../apps/web/e2e/after-sale.spec.ts) 的第一项。需配置 SHOP_E2E_STATE 为当前实例绝对目录、SHOP_E2E_URL 为其本地 URL，并在实例目录预建 receipts 和 artifacts。确认合成客户、客服审批和模拟退款成功后运行 `python -B -m tools.shop_e2e.m54_refund --state "$state"`。只使用已完成的本地合成回执，重投同一消息，核对消费确认增量为一、无积压和停放、MySQL 中账本与退款事件各一。该方法测试重复投递的幂等性，不模拟生产支付或证明消息恰好一次投递。

## 本版结论

4 并发对照中，固定轮询的 P95 中位数为 851 ms，提前唤醒为 1,056 ms，吞吐从每秒 5.47 次变为 5.55 次。延迟目标未达到，保留原默认轮询。后台执行、首事件和工具阶段也变慢。下一轮宜交换实验顺序、重置等量历史，逐请求分开统计终态写入到浏览器接收之间的间隔。
