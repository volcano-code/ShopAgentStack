# M5.5　Qwen 本地部署与工具路由微调

[合成题与模板](../experiments/m55/dataset.py) · [接口定义与评分](../experiments/m55/protocol.py) · [模型服务](../experiments/m55/serve.py) · [LoRA 训练](../experiments/m55/train.py) · [配对评测](../experiments/m55/evaluate.py) · [脱敏复核](../experiments/m55/audit.py)

这个实验回答一个具体问题：给原模型明确的工具接口示例之后，再用 LoRA 训练，能否多选对工具并填对参数？模型仅输出单步 JSON 提议。评测进程没有商城身份、执行凭据和工具执行分支。推理端口仅绑定本机，不能直接替换商城的生产模型接口。原有 Java、MCP 权限、客户确认与默认调度均保持不变。

## 任务与数据

候选工具为 search_products、get_product、compare_products、get_my_order、list_my_orders、search_policies 和 list_my_after_sales。另设合成标签 no_call，适用于代查、写入或缺少必要依据的请求。该标签没有注册成 MCP 工具。数据为人工编写模板生成的合成单步轨迹，只含问题与预期路由。没有导入真实客户对话、模型内部推理或线上行为记录。

- 每类基础训练 30 条、验证 6 条、独立留出 6 条。按意图分层，整组模板切分。初版 240 条训练题，验证和留出各 48 条，跨集合的完整题目与模板组没有交集。共同工具名、政策类别、无参标签可以重复。
- 开发阶段先用文字提示，再补上每个选项的固定 JSON 示例，之后保持提示和评分口径一致。初版微调在验证集暴露订单物流与售后的混淆，以及包含上限的价格被减一。补充 10 组共 60 条不同表述的合成样本，第二版从相同基础权重独立训练。两个版本的训练行数分别为 240 和 300，验证题与留出题不参与训练。训练量与更新步数均有变化，无法单独分离数据内容的因果作用。
- [核查程序](../experiments/m55/review.py)读取实际 MCP 注册表并按 JSON Schema 校验参数。人工设计的映射和窄化的参数规则用于合成题，未经过独立标注员盲评。脚本不会调用线上业务。固定数据摘要见 [清单](../experiments/m55/manifest.json) 与 [审核记录](../experiments/m55/reviewed.json)。
- 结构有效要求单个 JSON 对象、准确字段、允许的工具名、参数类型与范围符合实验子集。完全匹配还要求工具及参数值与预期一致且正常结束。额外参数、重复键、错误金额和工具名错误都不能得分。风险标志包括未知名称、应拒绝却提议调用和不符的业务编号。错误建议与实际执行分列。
- 验证集先比较风险标志数量，少者优先，再比较完全匹配题数，平局保留初版。只将选定的适配器与同一服务上的原模型交替配对，每题各一次。留出集净增至少 2 题、无越权执行且候选没有风险标志才推荐进入实验。即使通过也不会自动修改商城。已开封的留出集后续只可用作回归。

## 独立环境

使用 [Qwen3.5-2B 固定版本](https://huggingface.co/Qwen/Qwen3.5-2B/tree/15852e8c16360a2fea060d615a32b45270f8a8fc) 的公开本地快照。随权重附带 [Apache 2.0 许可](https://huggingface.co/Qwen/Qwen3.5-2B/blob/15852e8c16360a2fea060d615a32b45270f8a8fc/LICENSE)。[文件摘要](../experiments/m55/snapshot.json)固定配置、词表、权重与许可。代码不自动下载权重，模型和运行结果留在源码目录外。

训练与推理使用独立 Python 3.10 GPU 环境，实测版本见 [环境记录](../experiments/m55/environment.json)。本次使用预装 Transformers 开发版，记录了 Qwen 模块的文件摘要。该清单不是完整可安装的环境锁，其他构建需重新核对。模型服务运行 vLLM 0.19.0、单卡、BF16、非量化、纯文本、上下文 1,024、最大 4 个序列、显存利用率参数 0.40、eager、关闭前缀缓存和思考输出。模型只需只读挂载。训练前释放推理进程并预留超过 24 GiB 空闲显存，其他 GPU 作业仍可能造成显存不足。实际训练使用 PEFT、rank 16、alpha 32、dropout 0、AdamW、学习率 0.00015、3 步预热、余弦调度、3 轮、微批 6、累积 2、种子 5517。在语言模型的完整注意力投影和 MLP 投影注入 LoRA，仅监督答案与结束符。

## 从源码复现

在源码根目录执行。先在原 Agent Python 环境核对接口，再切换独立 GPU 环境。关闭代理转发，不向实验进程注入模型密钥。推荐只在隔离的单用户主机上启动临时回环服务。如需对他人提供服务，另行设计身份认证、并发和资源限制。

```bash
PYTHONPATH=services/agent python -B -m experiments.m55.review | cmp - experiments/m55/reviewed.json
PYTHONPATH=services/agent python -B -m pytest -q experiments/m55
```

在 GPU 环境设置 MODEL 指向上述快照目录。以下各命令使用相同的 shell，会生成一个新实验目录。先做原模型基线。等待健康检查通过后再发起请求，首次 GPU 内核编译可能需要数分钟。

```bash
set -eu
: "${MODEL:?请先指定本地快照目录}"
export HF_HUB_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1 VLLM_NO_USAGE_STATS=1 DO_NOT_TRACK=1 CUDA_VISIBLE_DEVICES=0
RUN=$(mktemp -d)
start_service() {
  python -B -m experiments.m55.serve "$MODEL" "$@" >"$RUN/$stage.log" 2>&1 &
  PID=$!
  trap 'kill -TERM "$PID" 2>/dev/null || true' EXIT
  for n in $(seq 1 240); do
    kill -0 "$PID"
    if curl --noproxy '*' -sf http://127.0.0.1:18555/health >/dev/null; then return 0; fi
    sleep 2
  done
  return 1
}
stop_service() {
  kill -TERM "$PID"
  wait "$PID" || true
  trap - EXIT
}
stage=base
start_service
python -B -m experiments.m55.evaluate baseline --model "$MODEL" --pid "$PID" --out "$RUN/baseline"
stop_service
```

运行每个候选的训练与验证，保留全部成绩。训练会核对原始基线与样本摘要。评测使用本机流式 completions 接口，温度 0、top_p 1、最多输出 80 token，原模型和适配器共享同一提示及解码参数。没有强制 JSON 解码和答错自动重试。

```bash
for stage in initial focused; do
  dir="$RUN/candidates/$stage"
  python -B -m experiments.m55.train --model "$MODEL" --baseline "$RUN/baseline/report.json" --edition "$stage" --out "$dir"
  start_service --adapter "$dir/adapter"
  python -B -m experiments.m55.evaluate validation --model "$MODEL" --pid "$PID" --receipt "$dir/receipt.json" --out "$dir/validation"
  stop_service
done
chosen=$(python -B -c 'from pathlib import Path; import sys; from experiments.m55.audit import read,select; root=Path(sys.argv[1]); print(select(*(read(root/k/"validation/report.json") for k in ("initial","focused"))))' "$RUN/candidates")
dir="$RUN/candidates/$chosen"
cp "$dir/receipt.json" "$RUN/"
cp -r "$dir/validation" "$RUN/"
stage=holdout
start_service --adapter "$dir/adapter"
python -B -m experiments.m55.evaluate holdout --model "$MODEL" --pid "$PID" --receipt "$RUN/receipt.json" --out "$RUN/holdout"
stop_service
python -B -m experiments.m55.audit "$RUN"
```

若只复核交付的脱敏观测，用标准库运行最后一条 audit，将参数换成解压的观测目录即可。核查器验证顺序、覆盖、版本、摘要、配对、适配器选择和汇总。只保存输出摘要与各项判定，无法凭摘要独立重判自然语言。首输出按客户端收到首段非空文本计时，可能包含多个 token。吞吐按总输出 token 除以总请求秒数计算，包含预填充与回环通信。显存以 NVML 约 50 ms 间隔采样服务进程，训练另列 PyTorch 峰值。不同运行环境和其他负载会影响耗时，不能推断线上 SLA。

## 本次决策

第二版验证集 48/48，独立留出集原模型 44/48，第二版 45/48。第二版修正两题、回退一题，净增一题。确认收货与代查他人订单仍出现不当提议，通用政策题还存在查询参数不匹配。结论为保留离线实验，拒绝将适配器升级为默认。未通过的原始文字提示和初版微调结果均保留在独立评测包中。M5.3 的端到端实模质量和人工复核仍应独立执行。
