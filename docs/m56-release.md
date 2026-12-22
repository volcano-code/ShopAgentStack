# M5.6　求职版整合与复现

[本机调度器](../services/agent/shop_agent_stack/local_planner.py) · [题集](../experiments/m56/cases.py) · [实测驱动](../experiments/m56/evaluate.py) · [核算](../experiments/m56/audit.py) · [故障演练](../experiments/m56/replan.py)

## 先看一笔订单

上次买的 90 mL 杯子漏水，想了解售后条件，并用实付的 120% 选购更大的杯子。宿主识别任务并抽取预算，Qwen 只在可用技能中安排顺序。订单和政策可并行，选品必须等订单。Java 核实原款实付 49 元，宿主按分取整得到上限 58.80 元。回读商品后推荐标价 29 元、容量 300 mL 的玻璃杯，发布前再次读取有效条款。检索只覆盖当前候选页，结果不承诺全站最低价、受理或退款。

浏览器 → FastAPI → Agent Harness → 只读技能 → MCP → Java 业务服务。政策侧另由独立 A2A 进程提议检索方案，宿主决定是否采用。只有宿主能用本轮身份访问业务工具。Qwen3.5-2B 只接收策略、分支、已观察状态、待办与补查选项，不能看原对话、订单号、金额或令牌。ReAct 一次选择一步，Plan-and-Execute 提交分批计划。宿主检查依赖、次数和证据，使用核验字段生成答复。固定协作不调用模型。实际提交走独立客户预览与确认、客服审核和模拟支付链路。

## 哪组更合适

12 道开发题与 6 道预留改写各跑两次，轮换三组先后。每组每次独立会话，同一批共用合成账号与已支付订单。首测开发 72/72，预留 30/36。下表只统计修复后 108 次回归，包含重跑已知题。端到端从发起请求到 SSE 结束，P95 按最近秩计算。规划用量取本机 vLLM 的输入与输出之和。

| 策略 | 回归通过 | 模型请求 | 报告 token | 工具读取 | P50 / P95 毫秒 |
|---|---:|---:|---:|---:|---:|
| 固定协作 | 36/36 | 0 | 0 | 136 | 629 / 767 |
| ReAct | 36/36 | 70 | 15,432 | 136 | 1,149.5 / 2,269 |
| Plan-and-Execute | 36/36 | 36 | 8,264 | 136 | 1,091 / 1,198 |

同一批任务上，先规划比逐步规划少 34 次推理、少 46.45% 规划 token。两种提示长度不同，无法把差异完全归于决策次数。固定路径在该题集上同样通过且时延最低，保留默认行为。单机共享资源，部分时段并行运行其他验收，未做服务容量推断。没有启用 LoRA、外部模型或真实支付。

- 初期开发预跑 66/72。D05、D07、D12 的一次性规划各两次被拒，均未开始读工具。拆分策略提示并补足依赖示例后，强制重建容器核对模块哈希，避免旧进程继续使用历史实现。
- H05 预留首测三组各失两次。按实付比例选购被识别为退款基数，动态组没有进入模型，固定组只查政策。修正仅作用于协作中直接修饰选购的比例，独立退款、跨单和部分退款仍按原规则处理。六次记录均为 COMPLETED，任务判分全部失败。旧记录保留，修后不再视作盲测。
- 故障注入使用真实本机模型和模拟业务工具。首次补查计划被拒。拆分重规划提示后，政策连续两次为空，仅补查一次，订单详情读一次，保留一个已核推荐，引用数为零。共 6 次业务读取。单独的模型停机检查要求两条动态路径失败且无工具调用，随后显式选择固定协作可用。
- 评分检查终态与单一答复、请求重放、只读、工具名称及次数、报价与订单等关键事实、政策引用、A2A 和规划用量。只留有限标签与计数，无法从摘要重新判读整篇回答。自编改写共用少数规划状态，模型没有见到原问句。没有测开放域回答质量、真人满意度或线上泛化。[M5.3](m53-eval.md) 旧 M3 兼容项仅 15/40，仍保留为已知缺口。

## 只复算证据

把源码和脱敏观测解压到同一父目录，在 ShopAgentStack 根目录运行。Python 3.12 标准库足够。release 核对题号与重复次序、各组计数、程序摘要、故障降级、只读边界及账本结果。原先冻结的哈希清单只覆盖当时列出的文件，修后清单另含路由代码。

```bash
python -B -m experiments.m56.release ../m56-evidence
python -B -m experiments.m56.audit ../m56-evidence
python -B -m experiments.m56.audit ../m56-evidence/regression
```

## 从空状态启动

沿用 [本地依赖](m3-demo.md) 和 [M4.5 种子流程](m45-release.md)。Linux、Docker Compose、JDK 17、Node 24、Python 3.12。构建依赖和镜像需要预装或下载。使用独立合成环境，勿指向日常账户。省略 local-planner 时不会挂载推理目录。已有实例不会自动更新。

```bash
python -m tools.shop_demo doctor
python -m tools.shop_demo build
state=.local/m56-demo
python -m tools.shop_demo init --state "$state" --port 18056 --retrieval bm25 --fixture --a2a --local-planner --enable-seed-import
python -m tools.shop_demo up --state "$state"
python -m tools.shop_demo seed-preview --state "$state"
```

核对本次预览为 100 件商品、96 份政策。按 M4.5 用本次预览编号和摘要导入，再用 `seed-preview --publish-policies` 的新编号和摘要发布。开关只允许与本地 fixture 共用，禁止模型网络外联。配置可选不代表 GPU 已就绪。

另开终端，在 [M5.5 独立 GPU 环境](m55-local.md) 设置 MODEL 指向校验通过的原始快照。单用户 Linux，vLLM 使用相对 Unix socket，父目录权限 0700，Agent 仅只读挂载 socket 目录。不得把该目录共享给其他服务。前台运行直到出现启动完成，首次预热可能较慢。

```bash
python -B -m experiments.m56.serve --state .local/m56-demo --model "$MODEL"
```

主终端用 Agent 依赖环境。预热后注册合成客户，购买并模拟支付 10007 号杯子，打开 [购物助手](http://127.0.0.1:18056/app/assistant)，选择本机只读规划，选策略后点填入示例。刷新后按历史气泡查看原运行的来源，下拉框代表下一次请求。

```bash
(cd "$state/inference" && curl -fsS --noproxy '*' --unix-socket vllm.sock http://localhost/health)
out=$(mktemp -d)
export PYTHONPATH=services/agent:.
python -B -m experiments.m56.boundaries --state "$state"
python -B -m experiments.m56.replan --state "$state"
python -B -m experiments.m56.evaluate --state "$state" --split dev --out "$out/dev.jsonl"
python -B -m experiments.m56.evaluate --state "$state" --split frozen --out "$out/frozen.jsonl"
python -B -m experiments.m56.audit "$out"
```

驱动会注册新合成客户并创建模拟支付订单。输出文件必须为新路径。验收无效时退出非零，不补写虚构样本。浏览器集成另需安装 Playwright Chromium。使用干净状态，确认凭据及收据仅存私有目录。

```bash
export SHOP_E2E_STATE="$(realpath "$state")" SHOP_E2E_URL=http://127.0.0.1:18056
mkdir -p "$state/receipts" "$state/artifacts"
(cd apps/web && SHOP_E2E_LOCAL_PLANNER=true ./node_modules/.bin/playwright test --config=playwright.business.config.ts -g 'M56 local schedule|browser confirmation to staff refund')
sleep 8
python -B -m tools.shop_e2e.m54_refund --state "$state"
```

最后在模型终端按 Ctrl+C 停止推理，检查动态路径明确失败并手选固定协作恢复。停机保留私有目录，回退版本请用独立目录和端口重新初始化。

```bash
python -B -m experiments.m56.boundaries --state "$state" --offline
python -m tools.shop_demo stop --state "$state"
```

## 面试自验

从 D01 的三条轨迹讲到 H05 首测失败，解释为什么终态成功不等于任务完成。现场在 [依赖测试](../services/agent/tests/test_harness_m51.py) 增加一个先选商品再查订单的反例，验证工具零调用。再讲 [上下文压缩](m52-context.md)、[性能回退](m54-performance.md) 和 [LoRA 取舍](m55-local.md)。独立讲解、现场修改与人工盲评需本人或评审实际完成。
