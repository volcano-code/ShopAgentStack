# M6.1　商品规格与组合预算

[首页](../README.md) · [离线依赖与发布检查](m60-release.md) · [商品索引](m511-recall.md) · [商城权限](architecture.md)

在源码根目录使用 Python 3.12 和 Agent 依赖。下列一条命令执行 14 道历史题和 44 对开发题。直接运行 Python 宿主的选购流程，商品工具替换为合成目录回读。无需数据库、模型或密钥。失败时返回非零退出码。

```bash
PYTHONPATH=services/agent python -B -m experiments.m61.audit
```

## 从用户条件到商品卡

```mermaid
flowchart LR
  A[本轮请求与会话内修订] --> B{能识别全部限制与归属吗}
  B -- 否 --> Q[澄清或说明冲突]
  B -- 是 --> C[品名匹配或语义候选]
  C --> D[通过 MCP 查询商城]
  D --> E[Java 校验在售状态和逐件快照]
  E --> F{同一 SKU 满足属性和数量吗}
  F -- 缺证或冲突 --> Q
  F -- 是 --> G{存在完整且未超预算的组合吗}
  G -- 否 --> R[拒绝整组并说明依据]
  G -- 是 --> S[原子保存商品卡、答复与会话状态]
  S --> T[刷新时回放事件]
```

举例说明一轮核验。用户要“金属笔筒和绒面首饰盘，两件合计 79.99 元”。Java 回读的可售规格标价分别为 35 和 45 元。整单为 8000 分，超出 1 分，两张卡都不展示。改成上限 80 元后需重新查询。卡片显示选中规格单价。交易、预留库存与最终结算由商城另行处理。

| 入口 | 覆盖与限制 |
|---|---|
| 本机选购助手的单品、双品选购与比较 | 以百件合成目录为默认候选。明确品名走规则，其他需求可走本机索引，必要时最多一次受限选择。最多五次读取，90 秒总时限。模型不判断库存、不计算总价。 |
| 通用比较技能 | 检出具体限制时，只允许已启用商品召回且能确定两个品名及顺序的只读比较。否则提示补充。无约束的开放式多品比较仍走原流程，按商品标价说明。 |
| 旧 24 品名入口 | 保留原先支持的单价上限范围。对带真实 SKU 的记录按规格单价复核。遇到新属性、数量或整单限制时停止展示。 |
| 商城详情页及其他自由对话 | 详情链接跳转后由商城重新加载规格，不代选规格、不锁价。普通自由对话及其他业务路径没有全局接入这套过滤器。 |

- [解析器](../services/agent/shop_agent_stack/product_constraints.py)识别有限中文表达。只要、不要、优先分别表示必须匹配、排除和偏好。支持限定的颜色与材质、容量、长宽高、整数件数、每件或合计上限。长度用毫米，容量用毫升，金额用分。多件金额请指明每件或合计。双品不同规格写在各自品名前。未知语法可能无法识别，含糊的共同要求、复杂量词和多于两款的组合请分步说明。
- [SKU 核验](../services/agent/shop_agent_stack/product_evidence.py)逐行检查规格、标价及扣除已锁定数量后的库存。单规格可补充明确适用的商品级信息。多规格不能跨行借用证据。属性缺失、相互矛盾或数据格式损坏时不保证满足。偏好参与候选排序，不能放宽硬要求。
- [组合计价](../services/agent/shop_agent_stack/product_budget.py)搜索完整可行组合，数量乘以相应单价。逐件读回和目录代际检查不能保证多商品同时刻的一致性。金额凭据反映查询时标价，运费和优惠留待商城结算。
- [会话宿主](../services/agent/shop_agent_stack/local_shop.py)将待改口的商品名与归一化限制留在当前会话，不把被拒商品写成最近成功引用，不将价格、库存或临时放宽写入长期偏好。可用“改成奶油白”“本次颜色不限”“只买第二款”。新请求需重新查询。失败和停止不提交新任务。事件 constraint_check 只记录结果、字段、原因码及公开商品引用。刷新回放原事件。
- 在 Agent 进程设置 `SHOP_AGENT_STACK_PRODUCT_CONSTRAINTS=false` 关闭新条件能力，设 `SHOP_AGENT_STACK_PRODUCT_BASKET=false` 关闭带限制的双品组合。默认在百件选购入口启用。应在新实例部署时配置，不修改已封存的运行快照。

## 真实业务验证

使用[演示步骤](m512-release.md)构建并初始化独立新实例，启用 fixture、local-planner、local-shopping、product-recall 和 seed-import，预览并确认导入和发布。按[索引与 CPU 模型说明](m511-recall.md)在两个终端启动 BGE 索引及本机 Qwen，环境须提前备好权重与依赖。以下假设端口为 18077，且已安装 Playwright 和浏览器。仅对本次专用的合成实例运行，测试会注册用户，管理员夹具对测试商品临时清零库存或下架，并在 finally 中恢复。

```bash
export SHOP_E2E_STATE="$(realpath "$state")" SHOP_E2E_URL=http://127.0.0.1:18077
export SHOP_E2E_LOCAL_SHOPPING=true SHOP_E2E_PRODUCT_RECALL=true
mkdir -p "$state/receipts" "$state/artifacts"
(cd apps/web && ./node_modules/.bin/playwright test --config=playwright.business.config.ts -g M61)
```

浏览器覆盖匹配、冲突、缺证、缺货、容量、单价与合计边界、比较、改口回放及索引未更新时下架。同品一色售罄、另一色有货的交叉验证使用离线多 SKU 夹具。

## 切换已审核的目录

[同步器](../experiments/m61/catalog_sync.py)接收合成商城的完整导出和单独复核的标题集合。导出 JSON 根对象的 products 为数组。每行需整数 publish_status，可选 delete_status 默认 0。在售行需唯一且符合“系列 品名”格式的 name 以及非空单行 category、description、material、specification。审核文件为标题字符串数组。先核对导出完整性，遗漏视为下架，空数组会清空候选。使用索引侧离线环境运行。

```bash
export SHOP_AGENT_STACK_M61_STATE="$state"
export SHOP_AGENT_STACK_M61_MODELS=/path/to/local/models
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
PYTHONPATH=.:services/agent python -B - <<'PY'
from pathlib import Path
import json
from experiments.m61.catalog_sync import refresh_catalog

snapshot = json.loads(Path(".local/export.json").read_text())
approved = frozenset(json.loads(Path(".local/approved-titles.json").read_text()))
previous = ""  # 首次发布。后续填入上次成功返回的完整摘要
print(refresh_catalog(snapshot, approved, previous))
PY
```

在同一文件系统的暂存库按文本与模型摘要复用向量，校验完整性和前一版本后单机原子替换。宿主与索引读取同一目录版本。首发前用原版种子协议。发布后更新、回退均需携带上次返回的摘要重新发布完整导出。不要删除数据库文件来下架商品。摘要仅验证一致性，审核责任属于导入方。当前没有持续监听商城变更、分布式发布或多机容灾。

## 解读结果

[固定用例](../experiments/m61/cases.py)绑定商品、规格、件数与期望结果。[评分器](../experiments/m61/audit.py)拒绝重复、缺失、错组和非白名单调用。全部澄清无法通过。历史题要求全对，开发题明确可满足的完整通过率至少 95%，冲突误展示、未知误确认、越权调用和异常均须为零。无分母不评估。开发对照与 AI 代码复核都不能替代独立人工留出评测。
