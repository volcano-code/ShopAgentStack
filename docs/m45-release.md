# M4.5　从购物偏好到模拟退款

这条路线适合在本机演示跨会话偏好、只读协作、跨进程规划、客户确认和退款对账。回归测试引擎只支持有限句式。全程使用合成数据，关闭生成模型出站，无需 API 密钥。

[![商城、编排、交易与实验的边界](assets/m45-architecture.svg)](assets/m45-architecture.svg)

## 从空目录启动

解压源码后进入含 README 的根目录。已验证环境为 Linux、Docker Engine 与 Compose、Python 3.12、Node.js 24、JDK 17 和 Maven。首次构建需要依赖和镜像下载或本地缓存。这里用 BM25，不依赖 BGE 或 Milvus。请使用空闲端口和全新的状态目录。

```bash
python -m tools.shop_demo doctor
python -m tools.shop_demo build
state=.local/m45-final
python -m tools.shop_demo init --state "$state" --port 18039 --retrieval bm25 --fixture --a2a --enable-seed-import
python -m tools.shop_demo up --state "$state"
python -m tools.shop_demo seed-preview --state "$state"
```

核对本次目标、过期时间、100 件商品与 96 份政策。把命令中的占位值换成本次预览输出，首次确认只导入商品和政策草稿。

```bash
python -m tools.shop_demo seed-apply --state "$state" --preview <导入预览ID> --confirm <导入确认摘要>
python -m tools.shop_demo seed-preview --state "$state" --publish-policies
```

第二次核对发布清单并使用新值。预期 80 份客户政策、16 份内部政策。客户的引用只允许来自已生效且客户可见的版本。

```bash
python -m tools.shop_demo seed-apply --state "$state" --preview <发布预览ID> --confirm <发布确认摘要>
python -m tools.shop_demo status --state "$state"
```

确认 ready 为 true、model_network_enabled 为 false。已初始化的实例用同一目录执行 `up` 恢复，执行 `stop` 停止并保留数据，无需再次导入。源码改变后需重新构建并创建独立快照。详见[生命周期与可选混合检索](local-demo-m14.md)、[数据导入](demo-seed-m14b.md)和[跨进程规划开关](m43-a2a.md)。省略 `--a2a` 可只在本地规划。

## 演示路线

1. 打开[商城](http://127.0.0.1:18039)，用合成信息注册新客户。只买一件 49 元、90 mL 的浓缩咖啡杯碟（商品 10007），模拟付款，记下数字订单 ID。客服使用独立浏览器会话，初始账号在本机状态目录的 accounts.json 中。不要展示该文件。
2. 进入[购物助手](http://127.0.0.1:18039/app/assistant)，选择回归测试引擎。发送“我买水杯通常喜欢不锈钢，尽量不选塑料。请帮我记住。”核对后点击“开启并记住”。新建对话，打开协作开关，点击“填入示例”并发送。
3. 展开执行过程，查找政策规划、订单核实和选品。该订单单件实付的 120% 是 58.80 元。检查商品容量、库存、预算及引用。多笔符合条件的订单应先澄清。发送“这次给朋友买，塑料也可以。先别提交售后。”重新查看购物偏好，原记录仍然存在，聊天里没有提交按钮。
4. 关闭协作，发送“申请售后，订单 123，原因：杯子漏水，申请整单售后”，将 123 替换为本人订单 ID。预览后刷新，仍需点击“确认提交售后”。另用一笔订单测试取消，取消后不应出现新售后单。
5. 客服领取工单，核实后填写说明并通过模拟退款。在退款监控与对账页面核对结果。若提交回执丢失，先查原操作状态。模拟账本不连接支付渠道。

## 可复查的测试

以下命令供全新、可写的合成环境使用。浏览器用例会创建测试订单和工单，需要本机 Chrome。若 .local 下已有其他实例的账号或映射，请另建干净工作目录。只读核验会登录本机并写出本地映射，不会创建或发布政策。

```bash
npm --prefix apps/web run test:unit
export SHOP_AGENT_STACK_TEST_STATE="$PWD/.local/m45-final"
export SHOP_AGENT_STACK_WEB_URL=http://127.0.0.1:18039 SHOP_AGENT_STACK_BROWSER_CHANNEL=chrome
export SHOP_AGENT_STACK_M3_SEEDED=true SHOP_AGENT_STACK_M41_SEEDED=true
export SHOP_AGENT_STACK_M42_SEEDED=true SHOP_AGENT_STACK_M43_SEEDED=true
ln -s m45-final/accounts.json .local/p1-accounts.json
node scripts/import-policy-library.mjs --verify-only
(cd apps/web && ./node_modules/.bin/playwright test)
```

独立的[偏好开关对照](m41-eval.md)与[协作对照](m42-eval.md)验证规则和状态。角色由固定调度器驱动，远端只返回查询计划，MCP 负责工具调用，Java 保留业务写入权限。[图增强检索实验](m44-retrieval.md)的五组数据在离线环境产生，主题补查和图扩展均未接入本页的商城路径。未评测真实生成质量、模型费用、生产并发和长期稳定性。
