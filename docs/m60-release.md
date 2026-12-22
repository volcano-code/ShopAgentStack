# M6.0 本地审阅与离线复现

[项目首页](../README.md) · [M6.9 架构图](assets/diagrams/m69-system.png) · [M5.12 验收指南](m512-release.md) · [发布检查](public-release.md)

[M6.9 冻结指南](m69-freeze.md)给出当前版本的构建、故障演练、复算和交付边界。本指南适用于本版本的 Git 副本或完整解压的源码。源码根目录应包含 `services`、`experiments`、`tools` 和隐藏目录 `.github`。先用 Python 3.12 运行下面一条命令，无需安装依赖。

```bash
python -B -m tools.shop_quality.m60_release
```

成功时静默退出。失败时逐行打印缺失或类型不符的相对路径，退出码为 1。它检查演示所需的关键路径，不能证明源码完整、构建成功或线上版本一致。

## 离线回归

在源码根目录执行。若从 ZIP 开始，请在独立空目录解压。涉及 Git 忽略规则的测试需要仓库元数据，确认源码根及其父目录均不在 Git 仓库内后，在源码根目录执行一次 `git init -q -b local-test`。通过 Git 克隆的副本跳过此步。首次准备环境需要可用的软件包源或本地缓存。质量工具和 Agent 的 pytest 版本不同，分别使用虚拟环境。

```bash
python3.12 -m venv .local/quality
.local/quality/bin/python -m pip install -r tools/shop_quality/requirements-test.txt
python3.12 -m venv .local/agent
.local/agent/bin/python -m pip install -r services/agent/requirements.lock
```

依赖就绪后，下列检查无需启动数据库、模型或服务。前端使用 Node.js 24。

```bash
.local/quality/bin/python -B -m pytest -q -rs tools/shop_quality/tests/test_m60_release.py tools/shop_quality/tests/test_m512.py tools/shop_e2e/tests/test_m69_freeze.py
PYTHONPATH=.:services/agent .local/agent/bin/python -B -m pytest -q -rs \
  evaluation/test_m58_evaluate.py experiments/m59 experiments/m510 experiments/m511 experiments/m5116 experiments/m61 experiments/m62 experiments/m62r experiments/m63 experiments/m64 experiments/m65 \
  experiments/m66 experiments/m67 experiments/m68 services/agent/tests/test_run_lease.py
npm --prefix apps/web run test:unit
```

- M6.9 将早期评测、策略规划服务和 M5.5 到 M6.9 的实验或演练合同分开，每种 Agent 镜像共 20 组。每组独立生成 JUnit 并统计实际执行、跳过、错误与失败。空执行不得通过。M5.8 从主评测目录排除后单独执行，避免重复计数。容器内只测演练逻辑，真实停止与恢复需另开隔离商城。
- 发布检查和归档核查器使用临时合成记录，包含篡改摘要的反例。完整运行证据不进入 CI。
- M5.8 的测试位于 [evaluation](../evaluation/test_m58_evaluate.py)。其余各组验证配对与评分、拒绝错误记录、索引更新和语言任务。文件名含 live 的测试只核验合成记录。
- [工作流](../.github/workflows/shop-quality.yml)复用 Agent 镜像，在禁网容器里运行上述选购实验。两种追踪配置各自报告执行数与跳过数，不能合并为独立用例数。开启追踪时按 [Dockerfile](../services/agent/Dockerfile) 额外安装 [可观测性依赖](../services/agent/requirements-observability.txt)。
- [M6.3 长程任务](m63-long-tasks.md)单独生成 `m63.xml`。CI 核验任务脚本、配对顺序、事件终态与评分反例，执行数为零时失败。商城故障注入、真实服务重启和售后确认演练需在隔离环境中另行执行。
- [M6.4 独立评测与签收](m64-evaluation.md)单独生成 `m64.xml`。CI 使用合成数据检查任务隔离、排程、配对统计、策略晋级条件与人工盲评流程。执行数为零时失败。CI 不会读取封存题或替代人工签收。
- [M6.5 跨会话记忆](m65-memory.md)单独生成 `m65.xml`，执行数为零时失败。CI 用公开合成任务检查偏好召回、撤回和账户隔离。上下文采用率只反映注入结果，不能据此推算生成答案的准确率。
- [M6.6 受限协作与工具选择](m66-collaboration.md) 单独生成 `m66.xml`，核对冻结题、三组同预算决策与工具清单。真实本机 A2A 回环故障演练需启动临时子进程，另行执行。
- [M6.7 运行时与推理性能](m67-runtime.md) 在禁网容器单独生成 `m67.xml`，检查计时与对照实验、推理接口和目录发布，执行数为零时失败。租约测试随 Agent 单元测试运行。真实模型压测另行执行，CI 不下载模型权重。
- [M6.8 模型训练与推理](m68-training.md) 在同一禁网容器内单独运行 `experiments/m68`，生成 `m68.xml`，执行数为零时失败。CI 用合成样本核验数据分区、训练与评测协议、商品回读和推理缓存，无需安装 PyTorch，不加载权重或启动训练。真实训练与推理结果需另行复核。
- [前端路由测试](../apps/web/unit/agent-transport.test.mjs)区分召回、条件核验与模型调用。完整构建和真实业务演示另按[测试指南](testing.md)执行。

## 复算 M5.12

旧版协议绑定源码和目录摘要。先按归档随附的 SHA256SUMS 核对源码与证据，将两者分开解压。仅在冻结的 M5.12 源码根目录（Git 树 `a08af4e02fc3ee1dd09aaa512cb761e7943fa0f1`）运行，证据根目录与源码并列。

```bash
python -B -m tools.shop_quality.m512 ../m512-evidence
```

核对新题旧版 32/60、新版 55/60，历史回归旧版 55/60、新版 60/60。两组分母分开。M5.8 的 42 轮人工复核仍为 `pending`。只有当前源码时可以运行上方合成回归，无法据此复算历史成绩。

## 独立评测预案

截至本版，独立命题人和保管人均待确认，尚无可报告的独立留出集结果。历史开发题、14 条诊断和后续开发用例只作回归。

1. 初步设计为选购、长程各 60 题。根据开发试点与检出率模拟，在正式开封前冻结题数。按常规、歧义、冲突、应拒绝分层。逐题登记商品事实版本、允许集合、约束、期望与禁止动作和终止状态。按商品家族、意图模板和会话轨迹隔离开发题与留出题，改写同一模板仍归同组。百件商品均已用于开发时，必须注明仅验证未见模板。
2. 由未参与开发的保管人离线封存题目与答案，开发者不读封存题。策略、评分规则和运行预算冻结后仅开封一次。只能由开发方出题和保管时，明确标注为开发方封存集。
3. 每种策略每题运行三次，逐任务聚合后做配对比较，分别报告两组任务的通过数与分母、超时、错误和重试。重复运行不扩大任务分母，无分母记为未评估。程序核验事实与权限，盲评隐藏策略名，至少抽取 30 条由两人独立复核并记录分歧与裁决。
