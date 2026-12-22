# M5.8　本机选购进入真实商城

[选购入口](../services/agent/shop_agent_stack/local_shop.py) · [进程实验](../experiments/m58/restart.py) · [评测驱动](../experiments/m58/evaluate.py) · [离线复核](../experiments/m58/report.py)

本页保留 M5.8 的选购逻辑和实验条件。启用商品索引后的候选准入和确定性选择见 [M6.2R 对照实验](m62r-repair.md)，复现当前集成环境见 [M6.9 指南](m69-freeze.md)。

## 运行边界

只有独立合成商城显式开启 local-shopping 后，浏览器才可选择“本机选购助手”。原来的固定测试引擎、Qwen 技能规划、售后确认与退款链路不变。选购入口不接收外部模型配置，只有普通单独只读模式。默认关闭。

| 输入情况 | 实际行为 |
|---|---|
| 明确商品名，或只有一件可指代的上一轮商品 | 在 24 个商品标题中按名称匹配，不用模型，仍重新查询 |
| 已支持的用途 | 用本机 Qwen 从目录提议一至两件商品。提示中只含公开商品名与匹配到的预设用途词 |
| 范围不明、模型答非所问、请求写操作 | 受控澄清，不生成商品卡或售后预览 |
| 模型服务不可达 | 模型请求记为失败且用量未知，不换模型。另发明确名称仍可查询 |
| 进程中断 | 原运行标记 INTERRUPTED，客户可在同一会话内原样重新发送，最多复用一次核验通过的模型候选 |

用途校验结合短语与目录品类约束。名称路径使用唯一系列名和品类后缀，未知商品和复合表达仍可能匹配错误。仅支持明确的单个人民币预算上限。规则映射本身已包含大量品类信息。这次实验证明了接入、故障行为与核验边界，不能证明模型优于纯规则，也不能把 M5.7 的 token 节省照搬为商城节省。

商品目录只供提议。复用 M5.7 的解码与执行逻辑，最多一次模型调用、五次只读调用、90 秒期限。通过 MCP 搜索 Java 实时上架商品，要求标题唯一且有现货。两件时还须对比，发布前重新读详情，将引用、答复、任务快照和终态放在同一事务中。任何一次工具失败或资料变化都不能发布旧价。标价不保证结算价。

## 复现

在独立环境按 [商城依赖与种子说明](m45-release.md) 准备 Java、Web 与 Docker。使用 [本机模型说明](m55-local.md) 中的本地原始权重，无需外部 API 密钥。以下命令在源码根目录执行。

```bash
python -m tools.shop_demo build
state=.local/m58-demo
python -m tools.shop_demo init --state "$state" --port 18068 --retrieval bm25 --fixture --a2a --local-planner --local-shopping --enable-seed-import
python -m tools.shop_demo up --state "$state"
python -m tools.shop_demo seed-preview --state "$state"
```

分别预览并确认导入 100 个商品和发布 96 份合成政策，沿用 M4.5 的两次确认。在另一个终端进入 GPU 环境运行以下命令。

```bash
python -B -m experiments.m56.serve --state .local/m58-demo --model "$MODEL"
```

待服务就绪后打开 [助手](http://127.0.0.1:18068/app/assistant)，选“本机选购助手”，试用“烘焙时我想称重”“比较无线鼠标和键盘”“刚才那件多少钱”。第三句在多个候选后应要求澄清。已有实例是不可变快照，更新必须使用新状态目录。退出时在模型终端按 Ctrl+C，并运行 `python -m tools.shop_demo stop --state "$state"`。

主终端用 Agent 依赖环境，输出路径必须是新目录。若存在不通过的任务，评测进程将保留全量记录并以非零退出。不要在同一目录覆写首次结果。评测创建临时合成账户，严禁使用真实个人资料。进程恢复实验只退出隔离子进程。

```bash
out=$(mktemp -d)
python -B -m experiments.m58.restart --state "$state" | tail -1 > "$out/recovery.json"
python -B -m experiments.m58.evaluate --state "$state" --split dev --out "$out/dev"
python -B -m experiments.m58.evaluate --state "$state" --split fresh --out "$out/fresh"
python -B -m experiments.m58.report "$out" --split dev
python -B -m experiments.m58.report "$out"
```

使用已有证据时，从解压后的源码根目录运行 `python -B -m experiments.m58.report ../m58-evidence`。独立评审人使用对应卡片填写表格，再追加 `--reviews 本组评分.json`。缺项或跨组评分不能签收。

## 实测与判断

| 题组 | 整题通过 | 轮次通过 | 模型请求 | 报告 token | 工具读取 |
|---|---:|---:|---:|---:|---:|
| 开发 | 5/5 | 6/6 | 1 | 279 | 13 |
| 新题首测 | 29/32 | 33/36 | 14 | 3,928 | 60 |

新题 36 次重复提交都返回原运行，无预览、无操作事件、无预期集合之外的商品发布。13 号照脸需求、18 号园艺双用品、31 号第二轮从眼罩切到浴巾都未通过候选核验，停止在澄清。未保留原始模型输出，不进一步推断具体错误选项。题集为自编合成用例，不作外部泛化或线上效果结论。

恢复实验使用 Agent 容器里的独立临时 SQLite 及真实 MCP、Java、本地推理。首进程在成功搜索后退出，第二个进程重新申请授权，原运行保留中断记录，新运行未再次推理，执行搜索与详情回读各一次，发布一次答复。只复用同一账户、会话、问题、目录版本下紧邻的中断选择，期限从初始请求计 300 秒。原请求 ID 保持幂等，重试使用新请求 ID。凭据不写检查点，不自动恢复交易。该机制不支持多实例同时接管。
