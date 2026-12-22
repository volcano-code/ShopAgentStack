# M5.7　选购任务、回归与复核

[商城运行](m56-release.md) · [固定引擎路由](../services/agent/shop_agent_stack/fixture_routes.py) · [候选校验](../services/agent/shop_agent_stack/semantic_selection.py) · [合成任务](../experiments/m57/questions.py) · [本地评测](../experiments/m57/study.py) · [复核器](../tools/shop_quality/m57_review.py)

## 一张图读懂三条路径

```mermaid
flowchart LR
    UI[浏览器] --> API[FastAPI 与会话状态]
    API -->|只读协作| S[宿主分解与上下文]
    S --> F[固定流程]
    S --> Q[可选本机 Qwen 规划]
    F --> H[依赖、预算与授权校验]
    Q --> H
    H --> R[订单 / 政策 / 商品技能]
    R <-->|A2A 任务子集| P[独立政策规划进程]
    R --> MCP[MCP 业务工具]
    MCP --> J[Java 与 MySQL]
    J --> V[来源回读与受控答复]
    V --> UI
    API -->|独立售后路径| C[客户核对并确认预览]
    C --> A[Java 再校验与客服审核]
    A --> O[Outbox / RabbitMQ]
    O --> L[模拟退款账本]
    subgraph OFF[离线实验，无商城账户]
    T[合成原问题与上轮候选] --> E[字面匹配 / 本机模型 / 组合]
    E --> B[只读合成工具与快照复核]
    B --> D[配对判分与盲评卡]
    end
```

M5.6 商城中的本地模型只接收枚举状态。M5.7 在独立实验中让模型直接读取合成问题，决定选哪件、是否比较或要求澄清。该实验没有外联、预览或交易分支，也没有改变商城模型接收数据的范围。A2A 对端是独立的规则型政策规划服务。跨会话偏好需确认，场景记忆仍限办公、通勤、户外。图增强实验结论见 [M4.4](m44-retrieval.md)。

## 旧题修复与证据边界

固定测试引擎改进了指定型号、价格范围、重新选品、比较两至三件商品、否定申请、售后预览和双主题政策检索。公开种子中的名称仅用作搜索提示。引用和商品事实仍取自本轮查询并回读。用户需在页面确认交易。

M3 合成测试保持原有 40 题、46 轮、题目摘要与判据。M5.3 存档为 15/40。新版本在同一测试适配器下开发 30/30、预留 5/10，合计 35/40、41/46 轮。原通过项无新增失败。剩余问题涉及比较表达、发票咨询、多轮预算变更、补发规则和预览卡片。保留失败记录，不按预留题调优。引用数量无法判定结论完整性。M5.3 四组实验中单 Agent 的库存变化 D10 仍未完成，三种协作均通过。

## 新实验如何计分

- 24 个预先选定的公开商品标题。6 个开发场景、36 个单独封存的合成场景，后者含 6 个两轮任务，共 42 轮。各组按题轮换执行顺序，跨题清空状态。多轮只传本组上轮实际发布的候选。自编改写不构成独立外部基准。
- literal 在目录中匹配唯一系列词或名称后缀，支持单一上轮指代。qwen 每轮推理。cascade 先用相同的字面匹配，有结果就直达，否则才调用模型。三组共享工具、候选、价格复核和评分规则。此处只覆盖明确的单个人民币上限。
- 原始 Qwen3.5-2B 使用离线 Transformers、BF16、CPU、8 线程、贪心生成，最多 8 个新 token。输入为标题菜单、上轮候选字母和本轮合成文本。模型只能返回一到两个目录字母或问号。超界、重复或格式不合规时拒绝执行。未加载适配器。
- 模型提议后，执行 [M5.3 合成适配器](../scripts/m53_replay.py) 的搜索、比较与回读。每件商品检索和回读各一次，两件再比较一次。发现数据变化则拒绝发布。计分要求候选集合、处理结果、引用编号和调用数全部正确。任务内所有轮次都通过才计一题。
- 首次运行到第 13 题结束时进程被终止。保留 39 条完整记录，随后按第 14–19、20–27、28–32、33–36 题分段执行，题号与组序不变。首段复核卡按已记录提议和同一目录重放宿主只读逻辑生成。各段耗时受机器负载影响，不用于吞吐或时延宣传。
- 开发例中，询问洗碗机时模型选中了厨房电子秤。真实存在且已回读的候选也可能答非所问。自动成绩不能代替独立评阅。

## 预留集结果

| 策略 | 整题通过 | 轮次通过 | 实际模型调用 | 输入与输出 token | 合成工具读取 |
|---|---:|---:|---:|---:|---:|
| 字面匹配 | 20/36 | 26/42 | 0 | 0 | 65 |
| 全程模型 | 26/36 | 32/42 | 42 | 13,414 | 94 |
| 组合 | 29/36 | 35/42 | 17 | 5,446 | 102 |

相较全程模型，组合节省 7,968 个 token，约 59.40%，业务读取增加 8 次。这里按分词器统计输入长度与实际生成序列长度。组合在 18、23、24、29、30、34、36 号题失败，涉及相近品类、组合选购、目录缺失、换话题和歧义。没有根据这些题再调提示或上调默认策略。自动得分不能证明模型已能处理任意商品。未测付费推理。

## 复现

使用 Python 3.12 的 Agent 依赖环境运行宿主。模型子进程使用 [本机实验环境](../experiments/m55/environment.json) 中可读取该快照的独立 Transformers 环境。MODEL 指向 [M5.5](m55-local.md) 已校验权重，MODEL_PYTHON 指向该环境的 Python。不会下载模型、接入外部生成接口或写入商城。

```bash
export PYTHONPATH=services/agent:.
python -B -m pytest -p no:cacheprovider -q evaluation/test_m57_routes.py evaluation/test_m57_qa.py experiments/m57
run=$(mktemp -d)
python -B scripts/evaluate_m53.py validate
python -B scripts/evaluate_m53.py replay --split dev --repeats 3 --out "$run/m53-dev"
python -B scripts/evaluate_m53.py replay --split frozen --repeats 3 --out "$run/m53-frozen"
python -B -m experiments.m57.study --python "$MODEL_PYTHON" --model "$MODEL" --split dev --out "$run/dev"
python -B -m experiments.m57.study --python "$MODEL_PYTHON" --model "$MODEL" --split held --out "$run/held"
python -B -m tools.shop_quality.m57_review "$run/held"
```

解压源码与独立证据包后，可只用 Python 标准库复核摘要。各组提交完整的布尔评分表后，在相应命令末尾加上 `--reviews 评分文件路径`。空表、缺失、重复、跨组编号均拒绝。各次运行 ID 受耗时等影响，不能混用。

```bash
python -B -m tools.shop_quality.m57_review ../m57-evidence/held
python -B scripts/evaluate_m53.py audit ../m57-evidence/m53/dev/observations.json
python -B scripts/evaluate_m53.py audit ../m57-evidence/m53/frozen/observations.json
```

按 [本地商城指南](m56-release.md) 演示实时执行。模型、运行记录、人工评分和本机资料不入源码。未进行外部模型四组生成实测。独立评阅和本人现场演练需由实际参与者完成。
