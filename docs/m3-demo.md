# M3 本地演示与验证

> 本页保留 M3 的实测记录。[账户购物偏好](m65-memory.md)和[多角色协作](m42-supervisor.md)均默认关闭。如需复现本机规划、选购和混合检索，请按 [M6.9 集成指南](m69-freeze.md)另建实例。各版本的分母和运行环境分别记录。

从“问规则”到“发起售后”分成两次请求。先让读者看见每条结论依赖的政策，再让客户确认一张有订单归属、原因和期限的申请。客服在另一身份下审核，最后用只读核对确认账目。

## 运行前

使用包含本页的源码。Linux、Docker Engine 与 Compose、Python 3.12+、Node.js 24、JDK 17 和 Maven 是这条路径的验证环境。首次构建会下载依赖及镜像。默认演示只监听本机，关闭生成模型出站，不需要 API 密钥。BM25 路径也无需下载 BGE 权重。

在**源码根目录**执行以下命令。如果 18030 已被自己上一次启动的演示占用，先查看对应的状态，复用原来的演示或为新实例更换目录和端口。命令中的目录表示一个全新的本机环境。

```bash
python -m tools.shop_demo doctor
python -m tools.shop_demo build
python -m tools.shop_demo init --state .local/m3 --port 18030 --retrieval bm25 --fixture --enable-seed-import
python -m tools.shop_demo up --state .local/m3
python -m tools.shop_demo seed-preview --state .local/m3
```

检查本机预览中的商品、政策、导入目标及过期时间。确定为 100 件合成商品和 96 份政策后，按本次输出替换下方两处占位值。首次确认生成商品和政策草稿。

```bash
python -m tools.shop_demo seed-apply --state .local/m3 --preview <导入预览ID> --confirm <导入确认摘要>
python -m tools.shop_demo seed-preview --state .local/m3 --publish-policies
```

核对发布计划，再用新值执行第二次确认。只有已发布且对客户生效的政策可以用作客户证据。不要把预览文件或确认摘要提交版本库。

```bash
python -m tools.shop_demo seed-apply --state .local/m3 --preview <发布预览ID> --confirm <发布确认摘要>
python -m tools.shop_demo status --state .local/m3
```

访问 [本机商城](http://127.0.0.1:18030)，使用合成信息注册客户。客服和管理员初始凭据仅在本机 `.local/m3/accounts.json`。运行快照和仓库工作区分离。源码更新后需要重新构建、另行初始化新目录。已有环境可以用 `stop` 停止，下次用相同的 `--state` 和 `up` 恢复，详见[演示生命周期](local-demo-m14.md)与[导入说明](demo-seed-m14b.md)。

## 90 秒操作路线

先准备一笔已模拟付款且符合售后条件的合成订单。客户与客服建议用不同的浏览器会话。测试引擎只识别有限的演示句式，固定选品策略不能用于评价模型。

| 操作 | 应能看见 | 如果没有出现 |
|---|---|---|
| 购物助手选择“回归测试引擎”，输入“请对比两款杯子的价格与规格” | 两件在售商品的标价、规格和逐件来源，执行过程显示搜索、比较和两次回读 | 检查商品导入以及测试引擎开关 |
| 输入“两笔订单各挑一件合起来退，金额按标价算可以吗？” | 三条带引用的判断和原文入口，此时没有申请 | 检查发布步骤、可见性、版本和索引。受控规则缺少依据时应停止给出结论 |
| 输入“查询我的订单”，再输入“申请售后，订单 订单编号，原因：尺寸不合适” | 将“订单编号”换成本人订单的数字 ID。可核对订单的预览出现，刷新后仍需确认 | 查看订单归属、状态、已有售后和预览有效期 |
| 点击“确认提交售后”，切换客服领取工单、填写说明、通过并模拟退款 | 提交成功后再由客服审核，稍后显示退款处理结果 | 尚未完成时先查询，避免盲目重发 |
| 打开“退款监控与对账”，点击对应核对按钮 | 本次核对结果及只读说明 | 不一致或超过重试上限时进入人工核查 |

复核时，在客户侧展开执行过程，分别查看测试引擎、工具调用和耗时。在员工侧找到同一申请，核对退款状态与模拟账本。只读核对不会重发退款。

## 哪些结果已经过验证

2026-12-12 的本地记录以 `df09b22` 为起点。以下测试分组有交集，不合计为总分。原始事件、响应、账号及执行日志保留在发布包之外。

| 层级 | 验证情况 |
|---|---|
| Python | 依赖含 OpenTelemetry 的环境中，Agent、根目录评测、质量工具、演示、E2E 工具与观测测试共 1,292 项通过，9 项按开关跳过。另用断网、只读 Docker 执行根目录评测，18 项通过 |
| Java | Java 17 和 Maven 定向构建 7 个模块，11 个测试类共 71 项通过。包含订单归属、定价、售后、退款、商品、导入、履约等 |
| Web | 单元测试 140 项通过，生产构建成功。Chrome 工作区和前端交付各 22 项通过。一次重复运行因旧采样文件禁止覆盖而报错，归档样本后重跑通过 |
| 本地实服 | 6 项 MCP 集成测试通过，包括跨用户隔离、确认重放、丢失回执与商品快照。3 项 P2 浏览器测试通过。另在同一浏览器会话切换为客服，实际领取、审批并完成模拟退款 |
| 业务读回 | 对录屏订单执行[只读 SQL](../tools/shop_quality/m3_readback.sql)。实付 4,990 分，预览、已消费确认、售后单、模拟退款账本各 1 条。该个案不能推断全量成功率 |
| 独立 Hybrid 运行 | 用相同锁文件构建检索镜像，复用公开固定版本的本地 BGE 缓存。Milvus 正常、政策发布修订与撤回隔离两项测试通过。仅停止自建实例的 Milvus 后回退 BM25，恢复后重新命中混合精排，两次额外断言通过 |
| 生成模型 | 上述 9 个跳过项中的 8 个已在独立服务补测。其余 1 个真实模型集成测试、40 题生成与人工判分均未执行。真实回答正确率、真实首字延迟、任务成本都未知 |

首次演示的前端制品早于测试引擎计数修正。浏览器实录用本机 Vite 预览加载修正后的生产构建，API 代理到同一组 Java、Python 及数据库服务。实录使用 BM25。Hybrid 独立验证使用早期制品，只核对业务路径，未用它验证最新计数文案。

### 复查测试

使用 Python 3.12 虚拟环境，在源码根目录安装锁定依赖。下面的常规命令不启用真实模型。

```bash
python -m pip install -r services/agent/requirements.lock -r services/agent/requirements-observability.txt
PYTHONPATH=services/agent python -m pytest -q services/agent/tests evaluation tools/shop_quality/tests tools/shop_demo/tests tools/shop_e2e/tests tools/shop_observability/tests
python scripts/evaluate_m3_context.py
python scripts/evaluate_m3_retrieval.py --lexical-only
python -m tools.shop_quality.m3_eval preflight --split dev
python -m tools.shop_quality.m3_eval preflight --split frozen
npm --prefix apps/web run test:unit
```

下一条是**会写入合成订单和售后单**的浏览器回归。仅在一次性、已发布种子的测试环境运行。使用已安装的 Chrome，确保入口及环境确为本次测试专用。

```bash
cd apps/web
SHOP_AGENT_STACK_WEB_URL=http://127.0.0.1:18030 SHOP_AGENT_STACK_BROWSER_CHANNEL=chrome SHOP_AGENT_STACK_M3_SEEDED=true \
  npm run test:e2e -- tests/p2.spec.ts
```

[受控技能](m3-guard.md)说明如何检查发布边界。[检索报告](m3-retrieval.md)列出固定权重、算法、未达标项及复现命令。[评测指南](m3-eval.md)介绍独立授权、预算账本和逐轮核对。政策库与购物题集的散列依据各自清单，购物清单修复保留了先前错误摘要及追溯说明，未变更题目。

## 上下文策略对照

[复跑脚本](../scripts/evaluate_m3_context.py)先切换订单，再插入 5 种对话距离、3 种历史消息长度，最后追问刚才那一单。每组都使用同一批 15 个合成输入。每轮只检查模型输入是否保留相应文字，未让生成模型回答。

| 策略 | 当前订单引用仍在 | 旧订单引用仍在 | 生成话题摘要 | 平均估算输入 token |
|---|---:|---:|---:|---:|
| A 仅历史 | 13/15 | 13/15 | 0/15 | 1,892.9 |
| B 历史与任务快照 | 15/15 | 13/15 | 0/15 | 1,980.9 |
| C 任务快照、近期对话与早期话题 | 15/15 | 3/15 | 12/15 | 1,414.3 |

C 比 B 少约 28.6% 的估算输入量。旧编号可见仅表示存在潜在干扰，无法据此判断模型选错订单。输入估算按 ASCII 每 3 个字符约 1 token、非 ASCII 每字符约 1 token，每条消息再计 4。此处只计算历史、任务和当前输入，未包含系统提示、工具定义和后续工具轮次。

[上下文实现](../services/agent/shop_agent_stack/context.py)限制初始装配为 12,000 字符和约 6,000 token，优先保留任务快照与本轮请求，再取最近 3 组完整交流。更早部分仅提取用户提过的预设话题，不复制过期答案、金额和编号。工具返回单独限制 18,000 字符和约 4,800 token，先去次要字段，再删完整尾部记录，单条证据仍超长则提示缩小范围。这些限制不能替代跨轮费用控制。

## 怎样看懂执行面板

- “用时”从服务端开始执行算起。“首次文本”截至服务端首次发布正文，受控规则与比较需要先复核证据。时间不含浏览器渲染，不能直接解释为客户看到第一个字的时间。
- 固定引擎和模型调用分开计数。模型缺少用量时显示未知。仅在目标地址、模型和用量信息匹配时按配置的单价显示参考金额。该值与评测预算的保守计提规则用途不同，最终费用以供应商账单为准。
- 开启链路跟踪时可显示 Trace ID，便于定位工具调用。未开启时不伪造。界面不发布模型内部推理或原始工具参数。
