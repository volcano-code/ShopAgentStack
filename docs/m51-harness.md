# M5.1　同一笔订单的三种调度方式

[执行器](../services/agent/shop_agent_stack/harness.py) · [业务调度](../services/agent/shop_agent_stack/supervisor.py) · [回归用例](../services/agent/tests/test_harness_m51.py) · [离线对照](../scripts/evaluate_m51.py)

M5.1 在原有水杯与售后申请条件场景中增加逐步决策和分批规划。固定流程仍为默认。本页实验显式启用回归测试引擎，两条新增路径都使用本地确定性决策，不调用生成模型。需要用本机 Qwen 规划同类任务时，另见 [M5.6 本机调度](m56-release.md)。业务服务仍然真实运行，退款使用模拟账本。

## 在商城中试一次

在全新的源码目录中，按 [M4.5 本机指南](m45-release.md)准备依赖。从以下命令开始，接着依次执行该指南的导入确认、发布预览与发布确认。全程使用下方 state 变量，不复用旧版目录或账号文件。

```bash
python -m tools.shop_demo doctor
python -m tools.shop_demo build
state=.local/m51-demo
python -m tools.shop_demo init --state "$state" --port 18041 --retrieval bm25 --fixture --a2a --enable-seed-import
python -m tools.shop_demo up --state "$state"
python -m tools.shop_demo seed-preview --state "$state"
```

1. 打开[本机商城](http://127.0.0.1:18041)，注册合成顾客，模拟购买并支付一件 49 元的浓缩咖啡杯碟（10007）。使用只有这一笔订单的新账户。
2. 在[购物助手](http://127.0.0.1:18041/app/assistant)选择回归测试引擎，开启多角色协作。分别在新对话中选择固定流程、ReAct 逐步决策、先规划后执行，点“填入示例”并发送。
3. 核对单件实付 49 元、限价 58.80 元、容量大于 90 mL 和政策引用。展开执行过程，观察新策略的计划记录与实际工具事件，再刷新检查回放。当前下拉框只决定下一轮，不改变旧轨迹。
4. 同一顾客再模拟购买一笔，另开会话重试。用户应先明确订单。即使初始计划包含选品，实际也不能跳过澄清。
5. `python -m tools.shop_demo stop --state .local/m51-demo` 停止并保留数据，后续用相同目录执行 up。关闭多角色协作恢复原聊天入口。

## 计划与执行的边界

| 策略 | 在正常复合题中的行为 | 政策首次未命中 |
|---|---|---|
| fixed | M4.5 规则安排订单和政策并行，随后筛选商品 | 按原规则换模板 |
| react | 每次选择一个技能，下一次决策能看到先前技能是否成功 | 可以选择一次补查或放弃政策结论 |
| plan_execute | 整体校验后逐批派发，同一批可并行核对订单与政策 | 丢弃未执行的旧批次，仅重排剩余技能，已完成订单不会重查 |

API 使用 `POST /sessions/{sid}/runs`。请求除原本的消息、provider 和 UUID request_id 外，可传 `"supervisor": true` 和 `"strategy": "react"` 或 `"strategy": "plan_execute"`。未开启协作的新策略请求返回 400，未注册的策略返回 422。同一会话复用请求号但改变策略返回 409。旧请求视为 fixed。

**技能与工具**　宿主先用 plan_for 判定支持范围、订单指向和预算条件，再将所需技能与 MCP 工具目录交叉核对。技能来自随源码审核的清单。新增技能需同时实现宿主处理逻辑、权限、依赖与测试，当前不支持加载任意第三方插件。政策原文回读属于宿主能力，不直接作为模型工具。A2A 只规划政策查询模板，独立于技能调度。

**模型适配**　规划器唯一可用的函数是 submit_schedule。例如 `{"batches":[["order","policy"],["product"]]}`。输入含任务类别、可选技能、剩余工具次数和结果状态，不含原始对话、订单号、价格、工具正文与密钥。宿主拒绝多调用、错误顺序、重复、未知字段和自行设置业务参数。模型不负责写入或生成最终交易结论。模型适配器受服务端 SHOP_AGENT_STACK_ENABLE_MODEL_PLANNING 开关控制，默认关闭，本机演示环境未启用。测试只替换供应商传输，未验证真实模型遵循度或模型自主理解自由问法的能力。

**限制与恢复**　每次规划输出最多 512 token，单次任务至多 4 次规划决策、一次政策重排、两次政策搜索、8 次业务工具、90 秒。继续沿用原共享模型请求预算。规划用量未知、超阈值或响应截断会停止。16,000 已报告 token 不能用作硬费用上限。停止操作会取消在途工作，晚到计划不再派发。断线后按事件 ID 续读。进程重启时在途协作标为 INTERRUPTED，保留已写事件并要求新请求重新核实，未实现自动续跑。

## 离线验收

在装有 Agent 依赖的 Python 3.12 环境从根目录执行。评测使用临时 SQLite 和 M4.2 的合成业务替身，禁用远端规划，不要求启动 Docker。可将 TMPDIR 指向本地可写的临时目录。

```bash
PYTHONPATH=services/agent python -B -m pytest -q -p no:cacheprovider services/agent/tests/test_harness_m51.py evaluation/test_m51.py
python -B scripts/evaluate_m51.py
```

退出码 0 要求 8 个场景各有三种策略且每种恰好一次。场景覆盖正常复合查询、简单选购、多订单、非本人订单、补查成功、持续缺证、发布前撤回与库存变化。每组检查读取工具、调用次数、关键字段、引用、唯一答复与终态。要求澄清、保留证据缺口或撤销推荐时，正确停止也算契约通过。脚本输出限本机保存。模型调用数为 0，回答准确率为 null。

浏览器专项需已导入并发布的独立测试商城、Chrome 和 npm 依赖。测试会注册合成顾客、模拟购买一件杯碟并检查没有生成售后单。

```bash
export SHOP_AGENT_STACK_WEB_URL=http://127.0.0.1:18041 SHOP_AGENT_STACK_BROWSER_CHANNEL=chrome
export SHOP_AGENT_STACK_M42_SEEDED=true
(cd apps/web && ./node_modules/.bin/playwright test tests/p2.spec.ts -g 'M5.1')
```
