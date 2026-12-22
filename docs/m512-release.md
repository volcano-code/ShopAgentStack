# M5.12 整合验收指南

[返回项目](../README.md) · [架构与信任边界](architecture.md) · [测试指南](testing.md) · [发布与分发](public-release.md)

本版面向单机合成商城。产品、编排和外部写入分别验收。模型效果按数据集、版本和判据单列，不能用测试数量代替。原始运行目录、评审记录、账号、模型权重和个人求职材料均留在源码之外。

## 选择演示路径

| 目的 | 路径 | 可以观察到什么 |
|---|---|---|
| 第一次看业务 | [BM25 与 fixture](m3-demo.md) | 用确定性引擎走订单查询、政策原文、售后确认和模拟退款。无需生成模型。 |
| 看工具与身份 | [协作](m42-supervisor.md)与 [A2A](m43-a2a.md) | 追踪只读角色和政策查询顺序。远端规划服务不能审批。 |
| 看可撤销记忆 | [偏好](m41-memory.md)与[分层上下文](m52-context.md) | 明示保存、新会话读取、临时覆盖、修改与删除。 |
| 看商品语义 | [商品索引与本机权重](m511-recall.md) | 启用商品索引后，按条件直接核验、语义召回与模型选择分别显示。 |
| 看本机规划与选购 | [vLLM 规划](m56-release.md)与[选购](m58-shopping.md) | 使用同一私有套接字服务两类请求。选购专用 CPU 适配器上限为 16 个输出 token，无法替代规划服务。 |

默认启动不启用上述模型和 fixture。完整演示需先按[本机指南](local-demo-m14.md)构建，再为新实例初始化。以下示例用 BM25 查政策，商品索引单独启用。

```bash
state=.local/m512-demo
python -m tools.shop_demo init --state "$state" --port 18074 --retrieval bm25 \
  --fixture --a2a --local-planner --local-shopping --product-recall --enable-seed-import
python -m tools.shop_demo up --state "$state"
python -m tools.shop_demo seed-preview --state "$state"
```

按[导入和发布流程](m3-demo.md)分别预览、确认 100 件商品和 96 份政策。仅在隔离环境使用合成账号。另开两个终端，在各自的模型环境里设置同一个 state，按上表准备 MODEL 和 BGE_ROOT。不要把服务套接字映射到公网。

```bash
# 检索终端
PYTHONPATH=.:services/agent HF_HUB_OFFLINE=1 python -B -m experiments.m511.index --state "$state" --models "$BGE_ROOT"
# GPU 终端
python -B -m experiments.m56.serve --state "$state" --model "$MODEL"
```

在“本机选购助手”里先问“我在家做甜点，需要称重”，再问“找个装戒指和耳钉的盘子”。前者可直接核验电子秤，后者使用语义召回。追问“它的预算只有44.99元”会显示超过上限的依据。换到确定性测试引擎，用已模拟支付的订单演示提交、审批和核对。选购助手没有下单权限。

## 复查归档证据

在源码根目录用 Python 3.12 运行。将同版脱敏证据包解压到源码外部，以下命令不启动模型、容器或网络请求。

```bash
e=../m512-evidence
python -B -m tools.shop_quality.m512 "$e"
python -B -m experiments.m5116.dashboard "$e/m5116" ../comparison.html
```

- [核查器](../tools/shop_quality/m512.py)按原协议检查任务、执行顺序、代码和目录摘要，并从逐题记录复算三份报告。开发集只作诊断。新题必须满足原门槛，回归要求各检查通过且零退步。历史回放与本次两组 HTTP 记录分别验证，召回组还要求至少一次模型调用。缺失、错配或不满足条件时命令以非零状态退出。
- [M5.11.6 对照](m5116-language.md)的新题 60 道中，旧版 32 道、新版 55 道通过。50 道有标注目标的题中需求数量判对由 22 道增至 48 道。10 道拒答另计。仍有 5 次过度澄清。历史回归 55/60 到 60/60，不能合并成新的盲测分母。
- [M5.8 独立复核](m59-ablation.md)针对早期版本的 42 个对话轮次。评审人仅接收空白复核页，按答案、证据和参数逐项判断。收齐两份原名导出文件后运行下方命令。输出中的 files_validated 仅代表文件通过校验，评审人独立性、分歧说明和签收需另行记录。没有文件时状态为 pending，AI 复核单列。

```bash
python -B -m tools.shop_quality.m512 "$e" --human ../ratings
```

## 重新执行集成检查

先安装[测试依赖](testing.md)。运行下面的浏览器套件会写合成订单，浏览器使用 Playwright 安装的 Chromium。确保新实例与本机服务已就绪，且没有其他流程操作同一套订单。

```bash
export SHOP_E2E_STATE="$(realpath "$state")" SHOP_E2E_URL=http://127.0.0.1:18074
export SHOP_E2E_LOCAL_PLANNER=true SHOP_E2E_LOCAL_SHOPPING=true SHOP_E2E_PRODUCT_RECALL=true
mkdir -p "$state/receipts" "$state/artifacts"
(cd apps/web && ./node_modules/.bin/playwright test --config=playwright.business.config.ts)
# 等待队列空闲、管理统计已显示确认后，重放已完成的合成退款
python -B -m tools.shop_e2e.m54_refund --state "$state"
# 输出路径必须是新文件
python -B -m experiments.m5116.live .local/language-new.jsonl --state "$state"
python -B -m experiments.m511.live .local/recall-new.jsonl --state "$state"
```

模型后端与推理精度可能影响结果。不要覆盖首次记录。停止两个本机模型进程后执行 `python -m tools.shop_demo stop --state "$state"`。该命令保留本机数据。

## 分发边界

本版本保留 [mall 来源与改动](../THIRD_PARTY_NOTICES.md)。只分发审核过的源码和合成素材。模拟账本不连接真实支付，政策索引采用单 worker，SQLite 会话不提供跨实例协调。图增强与 LoRA 仅为[检索](m44-retrieval.md)和[本机训练](m55-local.md)实验。公开发布前需按[发布规范](public-release.md)检查完整历史、作者、远端分支、依赖和分发许可。
