# 政策检索规划服务

商城宿主可以将“选择查询模板的先后次序”交给独立的 [A2A 1.0](https://a2a-protocol.org/latest/specification/) 服务。服务只处理两个枚举主题，返回一份短期有效的计划。它没有客户会话、原始订单、模型密钥、数据库或 MCP 调用权限。宿主仍需按自己的预算执行检索，并向 Java 核实原文、版本与发布状态。

## 服务契约

[实现](server.py)提供单工作进程的 JSON-RPC 子集。服务卡位于 `GET /.well-known/agent-card.json`，调用端点为 `POST /a2a`。接口版本为 `1.0`，卡片标注的服务版本为 `1.0.0`。

| 操作 | 限制与返回 |
|---|---|
| SendMessage | `ROLE_USER` 消息，规范小写 UUID4 的 `messageId`。只有一个结构化 part，`data` 中只有 `topic`。不传 `contextId` 时由服务生成。默认等待结束，设置 `configuration.returnImmediately=true` 可立即获得 `result.task` |
| GetTask | 按 `params.id` 取任务，直接返回 `result`。执行中没有结果附件，完成后返回一个签名附件 |
| CancelTask | 按 `params.id` 取消执行中任务。取消后无附件，晚到工作不能再发布。已终止任务返回 -32002，未知任务返回 -32001 |

| 输入 topic | 按优先级排序的模板 |
|---|---|
| `after_sale_application` | `application_title` → `application_clause` |
| `after_sale_eligibility` | `application_clause` → `application_title` |

输入只接受 JSON，正文上限为 4096 字节。任务先进入 `TASK_STATE_WORKING`，演示服务留出约 80 ms 的取消窗口。这个延时不能用于推断模型或线上服务性能。终态为 `TASK_STATE_COMPLETED` 或 `TASK_STATE_CANCELED`。同一保留期内，重复提交相同消息会获得同一任务。同一消息 ID 更换主题或上下文会被拒绝。任务只驻留内存，容量 256 条，按请求清理到期记录，达到容量后拒绝新任务。任务创建时设置 30 秒有效期，完成时从当前 Unix 整秒起重新计算 30 秒。到期或进程重启后不保证去重，不提供跨副本一致性。

调用携带 `A2A-Version: 1.0` 与专用 Bearer 凭据。凭据和结果认证码均通过部署专用密钥计算。结果绑定任务 ID、上下文 ID、原消息 ID、主题、模板顺序和到期秒数，字段顺序及序列化见 [plan](server.py)。只有持有该密钥的一方才能生成认证码。部署双方都持有密钥，无法借此区分两个密钥持有者。演示采用回环地址或 Compose 内部网络上的 HTTP，未提供 TLS、多租户授权、流式订阅或回调接口。不要将此服务公开到外网。

## 独立运行

在安装了项目 Agent 依赖的 Python 3.12 环境，从仓库根目录启动。以下命令生成只供本次回环测试使用的随机密钥，程序不会打印密钥内容。请勿复用商城令牌、模型密钥或部署实例的其他密钥。

```bash
umask 077
mkdir -p .local
export SHOP_PLANNER_KEY_FILE="$(mktemp "$PWD/.local/isolated-planner.XXXXXXXX")"
python -c 'import os, pathlib, secrets; pathlib.Path(os.environ["SHOP_PLANNER_KEY_FILE"]).write_text(secrets.token_hex(32))'
export SHOP_PLANNER_URL=http://127.0.0.1:18743
python -m uvicorn server:app --app-dir services/policy_planner --host 127.0.0.1 --port 18743 --no-access-log
```

在另一个终端使用单独的 Python 3.12 虚拟环境，并将 `SHOP_PLANNER_KEY_FILE` 设为刚才的文件绝对路径。按 [SDK 依赖清单](../../scripts/requirements-m43-interop.txt) 安装后运行 [官方 SDK 互操作检查](../../scripts/check_m43_interop.py)。检查结束后停止服务，并妥善移除该次测试生成的临时密钥文件。商城内集成可通过 `python -m tools.shop_demo init` 的 `--fixture --a2a` 组合显式启用。

仅运行服务端契约测试时，无需启动进程或安装独立 SDK。在项目 Agent 测试环境中执行以下命令。

```bash
python -B -m pytest -q -p no:cacheprovider services/policy_planner
```
