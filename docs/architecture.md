# 系统架构与信任边界

[文档首页](README.md) · [Agent链路](agent.md) · [工程实现](engineering-guide.md)

![从商品证据到售后对账](assets/diagrams/m69-system.png)

默认商品查询走 Java 和 MySQL，支持关键词与条件过滤。[本机语义召回](m511-recall.md)是可选路径，独立索引只提出候选，实际价格与可售库存仍由 Java 回读。政策检索只使用已发布且对客户生效的条款。商品索引与政策索引分别维护。

受控协作可选择[本机技能规划](m56-release.md)，也可启用[A2A 政策规划](m43-a2a.md)。前者决定有限技能的执行顺序，后者仅委派政策查询模板的排序，两者都没有审批权限。[M6.9 集成指南](m69-freeze.md)列出各开关和演练步骤。

## 进程与职责

| 服务/组件 | 责任 | 不应承担的责任 |
|---|---|---|
| `apps/web` + Nginx | 三侧UI、同源代理、SSE展示、客户确认 | 决定业务权限、保存明文API Key |
| `mall-portal` | 客户身份、下单、客户业务及内部授权接口 | 根据模型自报ID授权 |
| `mall-admin` | 员工角色、管理操作、退款消费者 | 让普通客服调用管理接口 |
| `shop-agent-stack-after-sale` | 原创业务域：售后、确认操作、政策、退款、咨询、商品、履约 | 代替所有上游业务代码 |
| `services/agent` | 会话、模型调用、受控循环、工具与证据处理、SSE | 直接修改业务数据库绕开Java规则 |
| `commerce-mcp` | MCP协议适配，将授权传递给业务服务 | 把模型输入视为登录身份 |
| `retrieval-worker` | 混合模式下处理政策快照、索引更新、向量召回和精排 | 让撤回的旧向量继续成为权威数据 |
| `policy-planner`（可选） | 接收枚举主题并通过 A2A 返回模板顺序 | 访问客户会话、订单、政策原文或业务工具 |

业务服务共享当前MySQL库。部署分进程不意味着已经实现独立数据库微服务、服务网格或分布式事务平台。

## 存储

| 存储 | 数据/作用 | 一致性说明 |
|---|---|---|
| MySQL | 用户、商品/SKU、订单、售后、政策与条款、Outbox、操作/咨询/履约记录 | 业务权威来源，关键写入使用事务/条件更新/行锁 |
| Redis | 上游登录相关缓存、验证码、订单号等能力 | 不将它宣称为新增商品缓存层或全站分布式锁方案 |
| RabbitMQ | 延迟取消等上游消息与新增模拟退款消息 | 可能重复投递，消费者必须幂等 |
| SQLite（Agent卷） | 会话、运行、事件、任务检查点、账户偏好、模型配置及加密的模型密钥 | 当前本地持久化方案。同机只读任务接管的适用范围见[租约实验](m67-runtime.md) |
| Milvus | 已发布客户政策条款的向量索引 | 派生数据；按代际更新，不能取代MySQL来源校验 |
| MongoDB | 上游模块依赖 | 不是本项目业务交易或RAG的权威存储 |

## 交易链路

```mermaid
sequenceDiagram
    participant C as 客户
    participant P as Portal
    participant DB as MySQL
    participant A as Admin
    C->>P: 提交购物袋与收货地址
    P->>DB: 校验归属/价格/上架状态，原子占用SKU库存
    DB-->>P: 订单事务提交
    C->>P: 模拟支付
    P->>DB: 检查订单状态，扣库存并释放占用
    A->>DB: 校验待发货及售后冲突，写模拟配送节点
    C->>P: 确认收货
    P->>DB: 检查归属与状态，事务写入完成状态/事件
```

退款与履约另有边界：模拟发货不再次扣库存；售后申请不等于审批退款；咨询工单也不产生退款授权。旧上游支付/取消入口中的部分路径已明确禁用，不能为通过测试随意打开。

## 从售后预览到申请

Agent 申请售后须先取得 Java 保存的预览，客户显式确认后才能受控提交。Java 在确认和消费时检查有效期、政策版本及消费状态，政策更新可能使旧预览失效。此时先复核新政策，再生成预览并请客户确认。若提交回执丢失，Agent 根据操作编号回读 Java 状态，避免重复发起申请。实现见[确认与核账](../services/agent/shop_agent_stack/app.py)和[操作事务](../services/commerce/shop-agent-stack-after-sale/src/main/java/com/macro/mall/shopagentstack/AgentOperationService.java)。

## 异步模拟退款

客服审批时，同一MySQL事务写入退款任务与业务状态。投递器发送RabbitMQ消息；消费者核验业务状态并以唯一记录/状态机抵御重复消息，写入本地模拟退款账本，完成售后并关闭订单。失败可重试，耗尽进入人工核实；监控页面提供只读核对。

这里的业务结果和模拟账本共享数据库事务，不是外部支付网关的跨系统一致性证明。Publisher confirm只证明消息投递阶段，不代表钱款退款成功。实现见 [RefundService.java](../services/commerce/shop-agent-stack-after-sale/src/main/java/com/macro/mall/shopagentstack/RefundService.java) 与 [RefundWorker.java](../services/commerce/shop-agent-stack-after-sale/src/main/java/com/macro/mall/shopagentstack/RefundWorker.java)。

## 政策更新

政策发布、修订、撤回会同时更新权威条款和索引任务。本机演示默认用 BM25。混合模式下由单个 worker 读取一致快照，构建对应代际的索引并在摘要校验后切换。混合服务不可用时，MCP 标明降级并使用仍有效的 BM25 结果。若检索前后权威目录的版本或生效边界变化，则拒绝本次结果。发布回答前再次检查政策版本、可见性和条款内容。

约束：只能按当前设计运行一个索引worker；扩大前需要任务租约、fencing和并发发布设计。实验集合与线上集合隔离，不能把离线草案直接当作客户政策。

## 权限与身份

- Portal/Admin分别登录；页面路由不是权限边界，后端仍需检查用户/角色。
- Agent通过Java换取短期执行授权，再传递给MCP；客户JWT和模型密钥不作为模型工具参数。
- 读取订单、咨询及客户配置均按所属用户限定。
- 敏感写入使用后端保存的预览与确认状态，不信任模型描述的金额或用户身份。
- 外部模型返回、政策正文和客户输入均视为数据，不能充当授权指令。

## 代码入口

- [原创业务模块](../services/commerce/shop-agent-stack-after-sale/src/main/java/com/macro/mall/shopagentstack)
- [管理员入口](../services/commerce/mall-admin/src/main/java/com/macro/mall/shopagentstack/admin)
- [客户入口](../services/commerce/mall-portal/src/main/java/com/macro/mall/portal/controller)
- [Agent运行时](../services/agent/shop_agent_stack/runtime.py)
- [MCP工具客户端](../services/agent/shop_agent_stack/tools.py)
- [在线检索服务](../services/retrieval/online.py)
- [网页入口](../apps/web/src/App.tsx)

## 部署边界

库存与业务流水覆盖本项目受控接口，不覆盖直接 SQL 和全部上游管理写入。部署采用本机 Compose，不包含 Kubernetes、自动扩缩容、生产监控告警、跨区域容灾或零停机数据库迁移。
