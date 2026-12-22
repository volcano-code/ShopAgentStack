# M6.9　从一次选购到售后确认

[首页](../README.md) · [源码检查](m60-release.md) · [构建与隔离](local-demo-m14.md) · [发布前核对](public-release.md)

用户把预算从 300 元改成 200 元，原先的搭配还有效吗？任务恢复时保留新预算和必需品等约束，再通过 MCP 读取商品，按当前可售规格核算价格、库存和整单预算。检查点没有锁定上次的 SKU。若顾客还要申请售后，旧预览不能替代新确认。下图按读、写和异步处理区分权限。

![顾客、Agent 运行时、商品和政策证据、Java 确认与模拟退款](assets/diagrams/m69-system.png)

## 四个问题分别判断

| 工程能否复现 | 策略是否晋级 | 独立人工签收 | 公开发布 |
|---|---|---|---|
| 本机合成商城、离线测试和版本化证据。下表列出验证入口，执行记录按版本区分 | 保留逐项决策，未启用实验性 LoRA、动态计划或完成唤醒作为默认 | M5.8 的 42 张评审卡待签收。M6.4 的 90 张卡仅为合成演练，独立命题、保管和双人盲评未完成 | [M6.9 版本与演示](https://github.com/volcano-code/ShopAgentStack/releases/tag/M6.9) · [远程质量检查](https://github.com/volcano-code/ShopAgentStack/actions/workflows/shop-quality.yml)。请按提交号匹配运行记录 |

没有真实用户流量，线上解决率、满意度和生产 SLA 均未测。不要把正确拒绝、阻断错误建议或后端幂等当作模型准确率。

## 先看工程证据

| 场景 | 实现与证据 | 如何判断 |
|---|---|---|
| 改预算、缺货、暂停和重启 | [长程任务](m63-long-tasks.md) · [真实重启脚本](../tools/shop_e2e/m63_restart.py) | 已终止请求重放不能再次执行。恢复后重新读取当前价格和库存 |
| 政策发布、修订、撤回与索引隔离 | [集成测试](../services/agent/tests/test_p3c_live.py) · [串行演练](../tools/shop_e2e/m69_hybrid.py) | 只读已发布且客户可见的条款，证据摘要与当前原文一致。Milvus 中断期间明确标出 BM25 降级，恢复后再验证混合检索 |
| 重新确认与重复退款 | [确认演练](../tools/shop_e2e/m63_confirm.py) · [重复投递](../tools/shop_e2e/m54_refund.py) · [账本回读](../tools/shop_e2e/evidence.py) | Java 拒绝旧政策与过期预览。重复提交只生成一份申请。消息重投后核对任务、金额、退款事件和模拟账本 |
| 有提升的模型是否值得用 | [训练与推理](m68-training.md) · [评测隔离](m64-evaluation.md) | 逐题核对成功与风险。对应该查的商品与应澄清的提问分别评分，保留未晋级结果 |

## 仅用公开源码复核

从仓库根目录执行。准备 Python 3.12 和[离线依赖](m60-release.md)。使用 GitHub 下载的 ZIP 时，若要运行依赖 Git 忽略规则的完整测试，请先在独立解压目录执行 `git init -q`。

```bash
python -B -m tools.shop_quality.m60_release
PYTHONPATH=.:services/agent python -B -m pytest -p no:cacheprovider -q \
  services/agent/tests/test_task_plan.py services/agent/tests/test_shopping_step.py \
  services/agent/tests/test_memory_scope_recall.py services/agent/tests/test_policy_hybrid.py \
  services/agent/tests/test_run_lease.py services/agent/tests/test_failure_matrix_m23.py \
  services/agent/tests/test_store.py services/agent/tests/test_task_store.py \
  services/agent/tests/test_background_orphans_m23.py
```

此组在本机执行 156 项，覆盖任务恢复、记忆、检索、租约和未决操作的异常处理。它不调用外部模型，不验证真实支付或生产容量。

## 可选的历史实验复算

仓库和 GitHub Release 不分发逐条运行记录。部分历史文档的复算命令仅供持有相应本地归档者使用。已有同版脱敏证据包时，解压后，进入 `m69-evidence/replay`，使用 Python 3.12 和该目录锁定的依赖。不需要权重、联网或启动商城。

```bash
set -eu
python -B test_replay.py
python -I -B replay.py > ../recomputed.json
cmp summary.json ../recomputed.json
```

覆盖 M5.12 和 M6.1 至 M6.8，含 M6.2R。每版使用对应的公开源码片段、协议和素材。具体入口在证据目录的 README 和 summary.json。按版本重算计数、同题配对和执行回执，不重新生成模型回答。CI 将历史证据复算留在交付侧，仓库内的合成测试单列实际执行数与跳过数。

## 重新演练隔离商城

以下流程只适用于独占的 Linux 本机、一次性合成订单和本地模拟支付。按[构建指南](m512-release.md)准备 JDK 17、Maven、Node、Chrome、Docker 及离线依赖，按[本机模型指南](m511-recall.md)准备 Qwen 和 BGE 快照。使用新解压目录，禁止复用日常商城数据。构建和准备检索模型可能需要预置公共依赖，模型请求保持本机运行。

```bash
set -eu
export PYTHONPATH=.:services/agent
export SHOP_E2E_STATE="$PWD/.local/m63-demo" SHOP_E2E_URL=http://127.0.0.1:18089
python -B -m tools.shop_demo build
python -B -m tools.shop_demo init --state "$SHOP_E2E_STATE" --port 18089 --retrieval hybrid \
  --fixture --a2a --local-planner --local-shopping --product-recall \
  --deterministic-selection --enable-seed-import
python -B -m tools.shop_demo up --state "$SHOP_E2E_STATE"
```

沿用 M6.3 的状态目录名以匹配重启脚本和浏览器检查。按[导入和发布步骤](m3-demo.md)把示例状态目录换成上面的目录，逐次核对预览后导入 100 件商品、发布 96 份政策。然后在两个模型终端分别运行下列两条命令。每个终端都从源码根目录运行，环境依赖见模型指南。`MODEL` 和 `BGE_ROOT` 指向本机已核验的快照。

```bash
PYTHONPATH=.:services/agent HF_HUB_OFFLINE=1 python -B -m experiments.m511.index --state .local/m63-demo --models "$BGE_ROOT"
python -B -m tools.shop_e2e.m69_cpu --state .local/m63-demo --model "$MODEL"
```

[CPU 演示入口](../tools/shop_e2e/m69_cpu.py)只监听私有 Unix 套接字，规划和选购上限分别为 128 和 16 个输出 token，最大上下文 1024。原 M5.11 CPU 服务只接受最多 16 个输出 token。二者共用套接字，只能启动其中一个。本版使用确定性商品选择器，启用本机模型不表示每个选品请求都执行生成推理。

下面各步串行。检索演练对本次实例的 Milvus 执行一次停止和恢复。使用镜像和业务网络单独启动临时政策测试容器，不修改运行中服务的网络。失败时检查服务状态和私有日志。查询可用后还需等待容器健康检查。不得并发运行故障脚本。

```bash
set -eu
python -B -m tools.shop_e2e.m69_hybrid
mkdir -p "$SHOP_E2E_STATE/receipts" "$SHOP_E2E_STATE/artifacts"
export SHOP_E2E_LOCAL_PLANNER=true SHOP_E2E_LOCAL_SHOPPING=true
export SHOP_E2E_PRODUCT_RECALL=true SHOP_E2E_M63=true SHOP_E2E_BROWSER_CHANNEL=chrome
(cd apps/web && node_modules/.bin/playwright test --config=playwright.business.config.ts)
python -B -m tools.shop_e2e.m54_refund --state "$SHOP_E2E_STATE"
python -B -m tools.shop_e2e.m63_restart
python -B - <<'PY'
from time import sleep
from tools.shop_demo.runtime import status
from tools.shop_e2e.m69_hybrid import STATE
for _ in range(60):
    if status(STATE)["ready"]:
        break
    sleep(2)
else:
    raise SystemExit("demo not healthy")
PY
python -B -m tools.shop_e2e.m63_confirm
```

重放退款前需已有该次浏览器测试的退款回执且队列空闲。初次回执排他创建，禁止复用旧回执冒充新结果。三端测试还需专用账号路径，以下软链接仅在新的空白工作目录中创建，不可覆盖现有配置。

```bash
set -eu
ln -s m63-demo/accounts.json .local/p1-accounts.json
export SHOP_AGENT_STACK_WEB_URL="$SHOP_E2E_URL" SHOP_AGENT_STACK_TEST_STATE="$SHOP_E2E_STATE"
export SHOP_AGENT_STACK_BROWSER_CHANNEL=chrome SHOP_AGENT_STACK_M3_SEEDED=true
export SHOP_AGENT_STACK_M41_SEEDED=true SHOP_AGENT_STACK_M42_SEEDED=true SHOP_AGENT_STACK_M43_SEEDED=true
node scripts/import-policy-library.mjs --verify-only
(cd apps/web && node_modules/.bin/playwright test tests/p2.spec.ts tests/delete-session.spec.ts tests/p3.spec.ts)
npm --prefix apps/web run test:v1
```

结束时先停止本次启动的两个本机模型进程。按[生命周期管理](local-demo-m14.md)确认项目归属、恢复状态并停止本次商城。保留首轮失败与补测，私有状态、凭据、完整浏览器日志和模型不进源码包。
