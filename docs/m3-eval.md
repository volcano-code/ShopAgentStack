# M3.3　按任务配对评测 Agent

命令入口为 `python -m tools.shop_quality.m3_eval`，只依赖 Python 3.12 标准库。在项目根目录运行。只有 `run` 可以联系本机 Agent。其余子命令处理本地数据。评测器单测使用合成事件验证计算过程，无法代表生成模型的实际表现。

## 1　先看计划与题集

```bash
python -m tools.shop_quality.m3_eval preflight --split dev
python -m tools.shop_quality.m3_eval preflight --split frozen
python -m pytest -q tools/shop_quality/tests/test_m3_eval.py
```

[题集](../evaluation/m3-tasks.json)中 30 个开发任务共 34 轮，包括预算选购 5、商品比较 4、一般政策 5、复合政策 5、多轮对话 4、订单查询 3、售后 4。10 个冻结任务共 12 轮。两组均为公开合成题，冻结组只用于最终回归。若用它诊断和调优，把已看过的试题转入开发集并创建新版本。不能称为外部盲测。

[清单](../evaluation/m3-manifest.json)固定规范化 JSON、原始 LF 字节与两个拆分的摘要。输入漂移先查差异，再决定是否换版。每个批次至多 3 个任务、6 轮、48 次模型尝试。各任务使用新会话，任务内按顺序追问。预检列出每批用例及是否需要传入 `--order-id`。执行时只有该占位符被替换，模板摘要固定，真实订单 ID 不写进观测结果。

## 2　隔离环境和预算

使用两个来源明确的应用版本和同一份评测代码。基线建议从 `df09b22` 构建，并单独记录为统一供应商参数而做的兼容改动。候选版记录实际部署的提交或源码快照 SHA-256。使用相同商品目录、已发布政策、检索模式、合成用户及同等状态的一笔已支付无售后订单。先确认测试账号只持有该订单，核实价格、库存与状态，再记录起始快照。演示环境默认不开放模型出站，参见[本地演示](local-demo-m14.md)。

付费执行要求单独授权。在隔离服务端为专用合成账户配置 `deepseek-flash`，确认请求发送 `thinking.type=disabled`。CLI 检查本人模型目录中 DeepSeek 对应型号已启用，源码、检索模式和关闭思考属于操作者声明。它不会修改模型设置。使用进程环境注入 `SHOP_AGENT_STACK_M21_BEARER`，其值为本机合成用户的完整 Authorization 头。不要把供应商密钥填入此变量或命令行。还需单独设置 `SHOP_AGENT_STACK_M21_PAID_OPT_IN=I_AUTHORIZE_PAID_MODEL_REQUESTS`。

以下是获授权后单批调用的命令示意，先准备私有输出目录和实际来源摘要。

```bash
python -m tools.shop_quality.m3_eval run --split dev --batch 1 --repeat 1 \
  --arm baseline --phase probe --source "$BASELINE_SOURCE" --retrieval bm25 \
  --endpoint http://127.0.0.1:18030/api/agent --nonthinking-ack \
  --execute-live --consent I_AUTHORIZE_PAID_MODEL_REQUESTS \
  --isolated-ack I_VERIFIED_A_DISPOSABLE_STACK \
  --out .local/m3/probe-01.json
```

- 开发集按 `baseline`、`candidate` 两臂交替跑相同批号。阶段选 `baseline`、`dev`。冻结组另需 `--split frozen --frozen-ack`，基线用 `--phase baseline`，候选用 `--phase final`。重复实验显式设 `--repeat 1` 到 `3`，每次用不同文件。保留首次失败，探测和例外重跑另存，不能覆盖首轮。
- 阶段上限为探测 5、基线 20、开发调优 30、最终 30、例外 15 元。CLI 共用 `.local/m3-budget.sqlite`，跨目录或跨版本必须通过 `--ledger` 指向同一绝对路径。保持单进程串行。累计估算达到 80 元后停止新批次，按 100 元上限校验预留。按每轮 10 万 token 预留 0.8 元，再用供应商报告的总 token 数按每百万 8 元记账。该口径故意偏保守，不能充当账单。真实硬限额须由供应商账户控制。其他客户端的费用不计入本账本。
- 用量缺失、传输中断或异常超支会停止后续请求。只有明确走确定性技能、用量摘要完整且请求数为零才记零。状态为 pending、unknown 或 overrun 时不自动恢复，须先与供应商核实并人工审查账本。不删除历史或切换账本重试。返回码 2 提示拒绝或轮次不完整，查私有记录。返回码 0 仅表示观察过程完成。
- 命令只访问 HTTP 本机 IPv4 回环地址，禁用代理和跳转。从不点击确认、取消、重试写操作或自动批量重跑。若收到待确认或失败，本任务停止追问。正常预览的目标是 WAITING_CONFIRMATION，不能推断已经申请、审核或到账。

## 3　独立业务核对和人工复核

对订单与售后批次，在执行前、后分别由隔离库只读账户设置合成订单的 `@oid`、`@member`，执行 [m3_readback.sql](../tools/shop_quality/m3_readback.sql)。每次须正好返回一行。先人工核实归属、金额与界面记录，确认无其他并发操作。把两个原始快照对象保存在本地审计文件对应条目。其结构如下，尖括号表示应替换的值。

```text
{"schema":"m3-mysql/v1","batches":[
  {"budget_ticket":"<本批观测文件中的票据>","before":<前快照>,"after":<后快照>}
]}
```

核对的字段是订单状态、实付分、售后数、模拟退款账本行数、已消费操作数和累计预览数。仅允许预览数按观察到的预览事件增加。缺审计时不判定订单及售后任务成功。审计是独立读取的输入声明，无法证明文件出处或用户全部历史，更不证明真实支付。需要验证确认后的幂等写入时，另跑 [M2.3 回执丢失实验](m23-fault-load.md)。

```bash
python -m tools.shop_quality.m3_eval review --input .local/m3/base-run-*.json --out .local/m3/base-sheet.json
python -m tools.shop_quality.m3_eval report --input .local/m3/base-run-*.json \
  --reviews .local/m3/base-sheet.json --audit .local/m3/base-audit.json --out .local/m3/before.json
python -m tools.shop_quality.m3_eval compare --baseline .local/m3/before.json \
  --candidate .local/m3/after.json --out .local/m3/paired.json
```

上面第一行的输入应和第二行相同，只包含原始观测。换一组文件名生成候选报告。省略 `--reviews` 和 `--audit` 可先查看可观测指标。模板不包含回答或批次成本，人工在隔离工作区通过运行 ID 对照原文与当时的业务依据，按 rubric 逐项打分，不允许模型自评。

1. 填写匿名复核人代号，如 `r-01`，不填真实身份。保留任务、轮次、运行 ID、回答与观测摘要。字段不可添删。
2. 标注回答正确性 `answer_correct`、引用支持 `citation_support`、跨轮约束 `context_preserved`、有证据可核对的参数 `parameters_correct`。取值为 true、false 或 null。无可核对依据时保留 null。订单与商品参数可从受控工具记录和业务卡片复核，不能由流畅文本推断。
3. 错误原因 `reason` 使用 none、retrieval、wrong_tool、parameters、context、unsupported、state、timeout 或 other。复核输出只记录标签，不补录模型回复、订单号、联系方式、原始工具参数或令牌。

## 4　如何解读结果

- 状态、工具与引用数量检查属于契约层。工具事件包含宿主复核，不能把它等同于模型自主选择准确率。日志只记录可见工具名和少量上下文计数。订单核对只给出是否匹配。引用数量不能证明语义支持。
- 一个任务中所有轮次均满足契约、人工确认回答、必要的引用与多轮复核、业务核对后才算成功。已证实的错误或未执行的计划轮次计失败，未确认的评分保留 null。每个比率同时给出预计数量、实际可评分数和通过数。只跑部分批次时，分母限于所选批次，不能外推全量。
- `all_three_trials` 只对覆盖三次重复的任务统计三次均通过。配对报告要求同一题集、模型、检索模式与相同任务和重复编号。缺评分时不输出该指标的整体提升率。请列出退化案例，不能只报告提升。
- `latency_observer_ms` 包含轮询和读回时间。`latency_server_ms` 与 `first_published_text_ms` 仅统计服务端有埋点的数据，首段文本可能是核验后的完整回答。命中确定性技能的轮次单列。缺用量不估总成本，每成功任务成本包含失败消耗。
- 私有输出文件使用独占创建，保留在忽略目录。公开前只选经人工核对的聚合数据，并说明模型、样本、环境、首次失败和指标边界。
