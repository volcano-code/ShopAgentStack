<div align="center">

<img src="docs/assets/brand/shop-agent-stack.svg" width="88" height="88" alt="ShopAgentStack 项目标识" />

# ShopAgentStack

**面向导购与售后的 AI Agent，支持跨轮选购、政策核验、客户确认与模拟退款追踪**

[快速开始](#快速开始) · [系统架构](#系统架构) · [产品展示](#产品展示) · [版本与复现](docs/m69-freeze.md) · [工程文档](docs/README.md)

</div>

## M6.9 · 购物助手什么时候应该停下来？

顾客把露营预算从 300 元改成 200 元。伞是必需品，灯可以舍弃。服务重启后，助手恢复的是预算和需求，价格与库存要向商城重查。申请售后时，助手只能生成预览。顾客确认后，Java 还会检查政策版本、有效期和消费状态。

[三分钟演示与下载](https://github.com/volcano-code/ShopAgentStack/releases/tag/M6.9) · [执行与事务边界图](docs/assets/diagrams/m69-system.png) · [GitHub Actions](https://github.com/volcano-code/ShopAgentStack/actions/workflows/shop-quality.yml)

演示视频按多次本机实验的合成轨迹绘制，片中“本地审阅版”指录制时的验收环境。可从下面三条路径检查实现。

| 关注点 | 阅读代码与证据 |
|---|---|
| 多轮选购 | [需求与 SKU 核验](docs/m62r-repair.md) → [改预算、暂停和接着办](docs/m63-long-tasks.md) → [跨会话偏好](docs/m65-memory.md) |
| 执行可靠性 | [政策检索与降级](docs/hybrid-retrieval-m13c.md) → [委派与取消](docs/m66-collaboration.md) → [断流续传和接管](docs/m67-runtime.md) |
| 评估和选型 | [受控消融](docs/m62-ablation.md) → [人工盲评流程](docs/m64-evaluation.md) → [LoRA 为什么没有晋级](docs/m68-training.md) |

[复现本版与查验故障处理](docs/m69-freeze.md) · [离线回归](docs/m60-release.md) · [许可和发布范围](THIRD_PARTY_NOTICES.md)

**验证范围**　100 件合成商品、96 份政策，退款使用本地模拟账本。快速启动默认不启用模型。M6.9 演练包含固定响应、受限的本机 Qwen 规划和确定性选品，未验证外部模型全链路。独立人工评测待签收，线上解决率、满意度及生产 SLA 未测。

<details>
<summary>展开 M6.1 至 M6.8 的分阶段实验、失败案例与结论</summary>

## M6.8　模型更愿意澄清，就代表选品更准确吗？

在 32 道内部隔离题上，增强提示让只读业务成功从 14 道增至 20 道，但在 16 道应该查询商品的题里，只查对了 4 道。三次独立种子训练的 LoRA 分别完成 21、19、20 道。前两个种子各提出一次不当下单请求，均被拦截。实验保留原始权重和现有商城配置。

[数据划分、训练和业务验收](docs/m68-training.md) · [本机实验与离线复算](experiments/m68)

## M6.7　首条进度出现后，还要等多久才能看到商品？

把模型排队、实际推理、工具调用、事务提交和 SSE 收尾分别计时。本机 48 轮配对实验中，固定规则完成 192/192，四档并发均达到唤醒方案的晋级要求。Qwen3.5-2B 完成 180/192，12 次超时集中在 16 并发，因此保留默认轮询。另用独立的只读运行库验证两个工作进程竞争、接管与事件续传。

[计时口径、门槛与复现](docs/m67-runtime.md) · [压测与故障演练](experiments/m67)

## M6.6　哪些核验值得委派？

从最近查询到的商品中指定数量和总预算，系统会按 SKU 合并库存、核对合计，并在发布前回读商品和政策依据。候选、预算和政策专家是进程内确定性函数，宿主复核其建议。跨进程 A2A 服务只规划政策检索模板顺序。48 组公开合成任务中，额外专家没有提高正确率，因此默认由宿主核验。按需委派比固定协作少调用 25 次专家。

[组合核验、A2A 取消与实验边界](docs/m66-collaboration.md) · [三组对照与回环故障演练](experiments/m66)

## M6.5　同一个账户，给家人买东西时该用谁的偏好？

显式启用后，客户可在“购物偏好”里按对象、品类和用途确认专属记录。普通选购可跨会话读取，临时要求优先。受限的本机只读选品不加载这些记录。55 组公开合成任务中，33 组应采用长期偏好，混合召回完整命中 32 组，结构化召回命中 28 组。另 22 组应当留空，两路均未注入。测量位置是发送给模型前的会话上下文，未评估真实生成质量。

[跨会话记忆、边界与复现](docs/m65-memory.md) · [三路实验与公开题集](experiments/m65)

## M6.4　模型选择和动态规划能否改善用户结果？

先判断系统有没有改选机会。公开开发题中，只有一道题满足按需调用条件，基线已答对。将同样的题多跑几次，也不能证明模型能纠正错误。

评测工具将选购和长程分开，锁定任务、场景比例、两组交替顺序与预算。用业务回执复核结果，按任务聚合三次重复，按同模板题簇重抽样。评审只看到打乱的需求与回复，分歧交给第三人。公开演练核对 360 条历史选购记录，并在单机离线环境执行 180 次长程任务。没有独立题集或真实人工评分，两个默认策略均保持不变。

[效果评测、复算与人工签收](docs/m64-evaluation.md) · [协议和评分实现](experiments/m64)

## M6.3　改预算、暂停任务和重启后续办

试着说“我有背包，藏蓝晴雨伞必需，营地灯可选，预算300元”，再把预算改成 200 元。助手会说明为何只保留 89 元的伞。把两件都改为必需品，助手会报告超出 28 元。暂停后可从同一会话继续。通过 MCP 重读商品，按当前可售规格复核价格、库存和整单预算。续办时不锁定上次的 SKU。独立的售后流程会拦截政策变更前的旧授权。

30 个公开开发任务各跑两种策略，共 406 轮。两组均满足 30 个任务的预期终态。动态流程少尝试 65 次工具调用，但整题 P95 从 617.3 ms 增至 642.7 ms。默认保留固定流程。本次比较使用确定性选品，故障按脚本注入，两组均未调用生成模型。

[七轮演示、可靠性边界和复现](docs/m63-long-tasks.md) · [任务规划器](services/agent/shop_agent_stack/task_plan.py) · [配对实验](experiments/m63)

## M6.2R　把选品错误定位到需求、候选和规格

“眼罩和 U 形旅行枕合计不超过 117.99 元”需要核验两件商品。系统读回两条规格，计算 39 + 79 = 118 元，告知超出 0.01 元，并保留整单要求。

固定修订后的解析器、原始召回和逐槽首选策略，逐步完善候选证据与准入校准，60 道已知开发题从 57 道通过增至 60 道。另用相同候选对比确定性、按需调用和每道合规题都调用模型的策略。每题重复三轮，三组各通过 180/180 次。模型调用分别为 0、3、162 次。全量调用的 162 次里有 159 次仅有一个合法组合，只有一道题存在改选机会。这批题参与过调试，无法证明模型增益或估计未见问题的准确率。

[逐题核对、评分规则与复现](docs/m62r-repair.md) · [选品实验实现](experiments/m62r)

## M6.2　选品时调用生成模型有帮助吗？

将同一批候选交给三种策略，在 60 道开发题上各运行三轮。确定性选择通过 159/180，仅歧义时调用本机 Qwen 通过 156/180，所有可调用题均使用模型通过 123/180。主比较差 −1.67 个百分点，逐题配对 95% 区间为 [−5.00, 0.00]。五道歧义题中只有一道可以改选，基线已答对。没有观察到增益，现有默认配置保持不变。

[复算完整实验、查阅失败题和限制](docs/m62-ablation.md) · [查看实验实现](experiments/m62)

## M6.1　商品规格与整单预算

试试“只要黑色的金属笔筒”，再说“改成奶油白”。助手只展示具备可售规格证据的商品。比较两款时，按每款实际规格的标价和数量计算整单。缺少证据或组合越界时不发布局部推荐。详见[核验链路、界面测试与目录更新](docs/m61-constraints.md)。

在 Python 3.12 和 Agent 依赖就绪后，可直接运行合成回归。历史 14 题和新增 44 对开发题单独计分。

```bash
PYTHONPATH=services/agent python -B -m experiments.m61.audit
```

</details>

## 从一次选购到一笔模拟退款

> “找个装戒指和耳钉的盘子。” “它的预算只有 44.99 元。”

助手先找到一件首饰盘，再回查这件商品的标价。标价 45 元，超出 0.01 元，第二轮撤回推荐。把“戒指和耳钉”拆成两件待购商品，或沿用过期价格，都会让这次决策出错。

ShopAgentStack 在合成商城里验证三个问题。

| 问题 | 实现与可复查结果 |
|---|---|
| 如何确定该找几件商品？ | [商品召回与约束判断](docs/m5116-language.md)区分并列用途和多件需求。60 个定向合成新任务同题对照由 **32/60 提升到 55/60**。仍有 5 次过度澄清，商品读取由 82 次增至 129 次。 |
| 模型该在哪一步介入？ | [三种调度策略](docs/m56-release.md)各跑 36 次修后回归。一次规划比逐步规划少用 **46.45% 规划 token**，固定路径最快。本机 Qwen 只在显式启用后参与规划或候选选择。 |
| 生成回复后谁能改订单？ | [业务链路](docs/architecture.md)由 Java 校验身份和订单。客户确认后才提交售后申请，客服另行审批。模拟退款采用事务 Outbox 和幂等账本，可重放消息核对结果。 |

选购成绩按完整任务自动判定。新题由开发方编制，尚无独立人工盲评。历史实验、接口回放与人工评分各有独立口径，见 [M5.12 验收指南](docs/m512-release.md)。

想先运行一个流程，可从[免模型演示](docs/m3-demo.md)开始。需要复现上面的选购示例，请另行启用[本机模型和商品索引](docs/m511-recall.md)。

## 项目实现与个人贡献

商城基础来自 mall；本项目在保留上游来源和协议的基础上，新增三端交互、AI 服务及下列业务能力。实现归属和上游修改分别记录于[工程实现与归属](docs/engineering-guide.md)与[第三方来源声明](THIRD_PARTY_NOTICES.md)。

| 方向 | 本项目新增或改造的内容 | 关键设计 |
|---|---|---|
| 三端业务 | 客户商城、客服咨询与售后工作台、管理员商品与政策管理 | 角色与数据归属校验、领取人权限、操作审计 |
| 交易与库存 | 改造上游下单校验，新增库存调整与模拟履约 | 权威价格、事务、锁顺序、条件更新、幂等事件 |
| 异步售后 | 新增审批后的模拟退款投递、消费与核对 | 事务 Outbox、RabbitMQ、幂等账本、有界重试与人工核实 |
| AI 应用 | 新增模型适配、LangGraph 工具循环与 MCP 业务工具 | 上下文预算、执行授权、确认预览、SSE 与会话恢复 |
| 跨进程规划 | 独立 A2A 服务只决定查询模板的先后次序 | 限定主题、签名与过期、任务去重、限时回退，权限与政策核验保留在商城 |
| 受控协作 | Supervisor 调度只读的订单、政策和商品角色 | 共享预算、一次重试、停止传播、父运行合并与单一终态 |
| 购物偏好 | 客户确认、查看、修改、停用、删除与过期清理 | 会员隔离、版本冲突检查、单轮上下文、按用途读取 |
| 商品选购 | 默认 MySQL 关键词与条件过滤，可选本机 BM25 与 BGE 混合召回、候选精排及模型选品 | 区分用途与比较、商品回读、逐件预算凭据与失败澄清 |
| 政策知识库 | 新增条款版本管理、索引更新和有界证据检查 | BM25 + Milvus、RRF、BGE 精排、发布可见性与引用复核 |
| 工程交付 | 新增合成数据、导入脚本、容器配置和分层验证 | 依赖版本锁定、浏览器/API 回归与故障恢复测试 |

**开发方式**　本项目由个人发起与维护，开发过程中使用 Codex 等 AI 编程工具辅助方案讨论、代码实现、问题定位、测试与文档整理。维护者负责需求取舍、变更审核与持续维护；实现范围与上游来源以仓库代码和来源声明为准。

建议从[一次 Agent 查询](docs/agent.md)、[一次交易与异步退款](docs/architecture.md)、[自动化测试](docs/testing.md)三个入口阅读，结合本地操作流程验证实现效果。

## 系统架构

[![系统架构：三端交互、业务服务、Agent 与异步退款](docs/assets/diagrams/m512-architecture.svg)](docs/assets/diagrams/m512-architecture.svg)

图中按职责组织模块，不表示每个节点都是独立部署的微服务；退款发布器与消费者运行在 Admin 应用内。图中省略部分交叉调用，按卡片和连线说明阅读；[服务与存储详图](docs/assets/diagrams/system-architecture.svg)给出了部署关系。Java 持有业务事务，Agent 不直接修改业务数据库；检索发布链路详见[系统架构文档](docs/architecture.md)。

| 层次 | 技术与职责 |
|---|---|
| 交互 | React、TypeScript、Vite、SSE、React Markdown |
| 业务 | Java 17、Spring Boot、Spring Security、MyBatis、Spring JDBC |
| Agent | Python 3.12、FastAPI、LangGraph、LangChain Core、MCP SDK |
| 检索 | 中文 BM25、Milvus、RRF、BGE Embedding / CrossEncoder（CPU） |
| 存储与消息 | MySQL、Redis、RabbitMQ、SQLite；MongoDB 为上游依赖 |
| 交付与验证 | Docker Compose、Maven、pytest、Playwright、Node.js 测试 |

Java 持有业务规则与权威数据，Python 处理模型编排与检索，TypeScript 呈现交互。依赖版本以 Maven、lockfile 和 Compose 配置为准。

## 产品展示

[查看完整图集](docs/showcase.md)。客户侧默认展开，客服与管理员侧点击标题展开；图片可点击查看原始尺寸。本地体验方式见[快速开始](#快速开始)。

<details open>
<summary><strong>客户侧 · 商城、商品问答与政策引用</strong></summary>

**商品目录** — 分类、搜索与商品卡片。

[![客户商品目录](docs/assets/screenshots/customer-storefront.png)](docs/assets/screenshots/customer-storefront.png)

**商品问答** — 按预算查询商品，展示规格说明与商品依据。

[![商品问答与依据卡片](docs/assets/screenshots/customer-agent.png)](docs/assets/screenshots/customer-agent.png)

**政策引用** — 结合订单查询与政策条款解释申请条件，咨询不自动提交申请。

[![政策检索与来源引用](docs/assets/screenshots/customer-policy-rag.png)](docs/assets/screenshots/customer-policy-rag.png)

[更多客户侧展示](docs/showcase.md#customer)

</details>

<details>
<summary><strong>客服侧 · 售后审核与模拟退款</strong></summary>

**售后审核** — 领取申请后填写审核说明，决定通过或拒绝。

[![客服售后审核](docs/assets/screenshots/service-after-sale-review.png)](docs/assets/screenshots/service-after-sale-review.png)

**处理结果** — 模拟退款状态、审核记录与凭证汇入时间线。

[![客服模拟退款完成](docs/assets/screenshots/service-after-sale-completed.png)](docs/assets/screenshots/service-after-sale-completed.png)

</details>

<details>
<summary><strong>管理员侧 · 商品、库存与政策管理</strong></summary>

**商品运营** — 查询商品、查看上下架状态并进入规格管理。

[![管理员商品目录](docs/assets/screenshots/admin-products.png)](docs/assets/screenshots/admin-products.png)

**规格库存** — 总库存、订单占用、可售库存与调整入口。

[![管理员规格库存](docs/assets/screenshots/admin-inventory.png)](docs/assets/screenshots/admin-inventory.png)

[政策管理与更多展示](docs/showcase.md#admin)

**订单履约** — 模拟发货、派送与客户确认收货形成完整时间线。

[![管理员订单履约完成](docs/assets/screenshots/admin-fulfillment-completed.png)](docs/assets/screenshots/admin-fulfillment-completed.png)

</details>



### 推荐体验流程

1. **智能选购**：客户浏览商品，向助手询问「推荐 50 元以内的玻璃杯」，查看检索结果、规格说明与商品卡片。
2. **交易履约**：加入购物袋、下单并模拟支付；员工在订单履约页模拟发货，客户查看配送动态并确认收货。
3. **政策问答**：询问「收到商品发现破损，申请售后需要提供什么信息、由谁审核？只查询规则，不创建申请」，查看政策条款和原文引用。
4. **人机协作**：客户确认提交咨询或售后申请，客服领取、回复或审核，客户查看处理时间线；模拟退款由异步流程完成。
5. **运营管理**：管理员调整 SKU 库存，查看审计记录，发布或修订政策并观察索引状态。

以上是本地交互路径；启动与角色账户说明见[安装指南](docs/getting-started.md)。

## 功能地图

| 客户空间 | 客服工作台 | 管理中心 |
|---|---|---|
| 登录注册、账户与模型设置 | 售后领取、审核与拒绝 | 员工角色管理 |
| 分类、搜索、分页与商品详情 | 异步模拟退款进度 | 商品上下架、SKU 库存调整 |
| 购物袋、下单与模拟支付 | 退款重试与只读一致性核对 | 库存调整原因与审计记录 |
| 订单、配送与确认收货 | 人工咨询领取、回复与解决 | 订单查询、模拟发货与派送 |
| Agent 问答、政策引用与售后预览 | 客户背景信息与处理动态 | 政策发布、修订、撤回与索引状态 |

## 核心实现

### 受控 Agent 与业务工具

FastAPI 接收会话请求，LangGraph 组织有界工具循环，自建 MCP 连接 Java 业务服务。订单与售后查询按登录客户隔离；商品工具从数据库读取可售规格；售后写入必须经过客户显式确认。

- **模型连接**：DeepSeek、OpenAI、Kimi 与自定义 Chat Completions 兼容服务；模型列表选择、连接测试、服务端加密存储密钥。
- **上下文管理**：有界历史、会话任务快照、宿主管理的商品引用；价格、库存和订单状态重新读取。
- **执行体验**：SSE 进度、可折叠工具记录、Markdown 回答、来源与业务卡片、停止及事件恢复；支持确认后删除个人对话。
- **运行约束**：工具白名单、短期执行授权、轮次与用量阈值、失败保留；来源校验通过后才发布有依据的回答。

详见 [Agent 与上下文设计](docs/agent.md)。

### 有版本的政策 Agentic RAG

[![政策 Agentic RAG：混合检索、证据检查与来源复核](docs/assets/diagrams/policy-agentic-rag.svg)](docs/assets/diagrams/policy-agentic-rag.svg)

点击图片查看矢量大图。蓝色表示检索，紫色表示证据编排，绿色表示来源复核与回答，琥珀色表示补查或证据缺口。索引维护单独列出，避免与单次问答流程混淆。

政策发布与索引任务使用事务 Outbox。MySQL 保存权威条款，Milvus 保存派生索引；检索按可见性、版本和代际约束，索引不可用时明确降级。同轮多条搜索先合并证据再统一核查，整个运行最多执行两次政策搜索。最终回答再次复核政策来源；模型的语义判断与来源一致性分别验证。

### 交易一致性与异步业务

| 问题 | 实现机制 |
|---|---|
| 并发下单、管理库存竞争 | 商品 → SKU 锁顺序、条件更新、原子占用与事务回滚 |
| 售后确认重复点击或响应丢失 | 按操作标识查回执，结果未知时只核账，Java 事务校验预览并限制一次消费 |
| 审批已提交、消息暂时未送达 | 同事务写业务状态与 Outbox，后台有界重试 |
| 重复退款消息 | 幂等消费、唯一模拟账本、业务结果同事务提交 |
| 重试耗尽 | 转入人工核实，保留错误与处理记录 |
| 客服并发领取 | 行锁与领取人权限，禁止其他员工代回复或处理 |
| 配送重复提交 | 订单锁、唯一配送阶段事件、客户归属检查 |

退款账本与业务库共享本地事务；该实现没有连接真实支付网关。设计及限制见[系统架构](docs/architecture.md)。

## 快速开始

推荐使用[持久化本地演示入口](docs/local-demo-m14.md)：Linux、Python 3.12+、本机 Docker/Compose、JDK 17/Maven 与 Node.js 24。
BM25 与原生 Milvus 模式已有 Ubuntu 托管启动/重启验收；这不代表每台开发机或 Windows/WSL2 均已实测。
以下命令适用于包含本页的源码快照。

```bash
# 在源码根目录执行
python -m tools.shop_demo doctor
python -m tools.shop_demo build
python -m tools.shop_demo init --retrieval bm25
python -m tools.shop_demo up
```

打开 `http://127.0.0.1:18030`。客户自行注册；客服/管理员初始账户只保存在本机
`.local/demo/accounts.json`。默认不启用 fixture，不配置或调用真实模型，也不开启 Agent 模型出站网络。
基础种子数据不等于自动导入全部商品/政策库。真实模型网络、显式非 AI 演示模式与
原生 Milvus hybrid 的选择见[本地演示指南](docs/local-demo-m14.md)。

```bash
python -m tools.shop_demo status
python -m tools.shop_demo stop  # 保留数据，下一次 up 复用
```

该入口不接管旧环境或迁移旧卷。历史 PowerShell/MinIO 路径保留在[原安装指南](docs/getting-started.md)，
不应将隔离 E2E 通过误认为旧 MinIO 镜像或旧普通启动入口已验证。

## 演示交付范围

| 已有入口 | 使用与限制 |
|---|---|
| 常驻本地演示 | `tools.shop_demo`；`stop` 保留数据，`destroy` 需要明确项目名确认 |
| 合成商品与政策导入 | [预览/确认说明](docs/demo-seed-m14b.md)；新环境显式启用，政策发布需第二次确认 |
| 加密备份与新目标还原 | [恢复指南](docs/demo-recovery-m14c.md)；仅同机、同镜像、关闭模型出站的 BM25 冷备 |
| CI 汇总 | [严格门禁与判定记录](docs/ci-required.md)；缺组、跳过和来源不匹配均拒绝 |

演示数据、支付/退款/配送均为合成或模拟。真实生成模型效果尚无独立验收结论；
BGE 向量与精排模型的工程验证不等于生成模型回答准确率。不要将备份包、密钥和运行数据库提交Git。

## 数据与验证

| 数据 | 内容 |
|---|---|
| 商品目录 | 100 件原创扩展商品、10 个分类、100 张独立 AI 配图；另有基础种子商品 |
| 政策库 | 80 份客户政策 + 16 份员工 SOP，共 288 条编写条款；员工材料不进入客户检索 |
| 业务夹具 | 合成用户、订单、咨询、售后和配送记录 |
| 评测材料 | 检索对照、Agent 契约、历史/任务状态消融、故障与只读性能实验 |

测试覆盖业务事务与权限、Agent 工具契约、三端浏览器流程、政策检索及异步退款故障恢复。测试入口与指标定义见[数据与测试](docs/testing.md)。会写入业务数据或暂停服务的测试应在隔离环境运行。

## 目录与源码导航

```text
apps/web/              客户、客服、管理员界面与页面测试
services/commerce/     mall 衍生模块与本项目业务服务
services/agent/        模型适配、Agent、MCP、上下文与会话存储
services/retrieval/    政策索引、混合召回与精排
deploy/                Compose、Nginx、配置与 SQL 迁移
catalog/               商品目录、图片及来源清单
knowledge/             政策编写源、条款目录与手册
evaluation/            题集、检索配置与评测工具
scripts/               构建、启动、导入与验证工具
docs/                  架构、API、运维、测试与展示
```

[工程实现与归属](docs/engineering-guide.md) · [代码结构与维护](docs/maintainability.md) · [API 导航](docs/api.md) · [运维指南](docs/operations.md)


## 适用范围

项目面向单商家合成业务。跨会话记忆仅限客户确认的四类选购偏好，默认关闭，没有自动画像或全量历史向量检索。未接入真实支付/快递、第三方商家 MCP 或网络搜索。默认商品查询使用 MySQL 关键词与过滤。可选选购路径另加百件商品语义索引，最终回读 Java。政策索引为单 worker，Agent 使用 SQLite 持久化，多实例扩展需要额外设计。

## 贡献与许可证

欢迎围绕具体问题提交改进，流程见 [CONTRIBUTING.md](CONTRIBUTING.md)，安全问题见 [SECURITY.md](SECURITY.md)。

原创代码与文档采用 [Apache License 2.0](LICENSE)。商城基础来自 **macrozheng/mall**，保留上游许可证、作者与修改声明；依赖、模型和素材遵循各自许可。固定上游提交及增量范围见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
