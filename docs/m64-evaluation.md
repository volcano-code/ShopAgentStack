# M6.4　如何区分工程通过、效果增益和人工签收

[项目首页](../README.md) · [选品基线](m62r-repair.md) · [长程基线](m63-long-tasks.md) · [测试依赖](m60-release.md)

**当前只完成公开数据演练。** 没有独立保管的正式样本，没有收到人工评分。开发或诊断数据始终禁止晋级和签收。选品保持确定性选择，长程保持固定流程。以下公开数字不能用于估计未见用户的成功率。

## 演练与证据

| 路径 | 输入与执行 | 结果 |
|---|---|---|
| 选购 | M6.2R 开发题 60 道，A′ 和 B′ 各 3 轮，重建原候选授权与宿主决策，按两组交替顺序导入 | 两组各 180/180，60 平。B′ 的 3 次生成、228 个 token 及耗时均来自历史记录。本轮没有新推理。 |
| 长程 | M6.3 公开脚本 30 个，固定与动态各 3 轮。每次新建临时 SQLite，执行真实调度和检查点逻辑，工具替换为内存中的合成目录 | 各 90/90，30 平。每组 609 轮，582 正常结束，预定的失败、中断、停止各 9 轮。工具尝试分别为 2,361 和 2,166。 |
| 人工 | 分轨打乱、去除完全重复的对话。保管人留存私有映射。 | 选购 60 张、长程 30 张，均无人工评分。 |

选购回放保留原记录用量和延迟。长程执行耗时受单机环境影响，不能与 M6.3 实际商城耗时相减。两组业务表前后计数均为空，本轮没有访问 Java、MySQL、外部模型或真实客户。工具只读限制由实际工具请求和回执检验。正式交接需保管方单独核对数据库与运行来源。

### 用现有脱敏包复算

以下命令在源码根目录执行，使用装好 Agent 依赖的 Python 3.12。把各阶段脱敏证据解压到源码同级，保留各自目录名。只核对本次结果时，仅需 m64-evidence。

```bash
export PYTHONPATH=.:services/agent
python -B -m pytest -q -rs -p no:cacheprovider experiments/m64
E=../m64-evidence
for track in shopping long; do
  python -B -m experiments.m64.study audit "$E/proof/$track" | cmp - "$E/proof/$track/summary.json"
done
python -I -B "$E/independent.py" "$E/proof" | cmp - "$E/independent.json"
python -I -B "$E/negative.py" "$E/proof"
```

重建试点模拟与重新演练需前版公开证据。使用新目录，禁止覆盖中断批次。每次新建的事件、任务标识与用时不同。

```bash
python -B -m experiments.m64.design ../m62r-evidence/proof --long ../m63-evidence/proof > ../design-rebuilt.json
cmp ../design-rebuilt.json ../m64-evidence/design.json
python -B -m experiments.m64.rehearse ../m62r-evidence/proof ../rehearsal
python -B -m experiments.m64.study deck ../rehearsal/shopping ../shopping-review
python -B -m experiments.m64.study deck ../rehearsal/long ../long-review
```

## 评测前先确认是否有机会观察到提升

[设计程序](../experiments/m64/design.py)逐轮判断三项条件是否同时成立。B′ 确实接管了选择，A′ 在本轮答错，且存在一个经过宿主核验能通过的合法动作。先按轮求比例，再逐题等权平均。这个上限假定模型永远能选对，未扣除时间成本。

10 道公开试点题没有介入。60 道开发题仅 dev-05 介入三轮，两个合法组合和一次澄清中有一个能通过，基线已选对。两批可纠正上限都为 0。长程开发题也全部打平。各批分别报告。只有在新场景下才能再判断收益。

每条路径先设计 60 道独立主任务。先锁定使用场景占比，不按基线对错筛题。另建偏重歧义、双槽、冲突和存在多个合法方案的诊断集。历史、试点、诊断与主集互不合并。初始规模不保证能检出收益。以独立题、真胜率 5%、无退步、题内三轮一致为假设，60 题同时过净增与区间门槛的模拟概率只有 36.05%。若每三题共用一个模板且题簇内相关系数为 0.5，模拟值为 12.30%。本例按 2,000 次随机试验计算。实际题簇结构、预算和目标检出率应在开封前确定，不依据开封结果追加样本。

## 保管人操作

使用受控私有目录，不要将正式任务、排程、映射或评分表放进公开仓库。完整样例结构可看开发包中的 keys.json、runs.jsonl 与 business.json，但独立题必须另行命制。

1. 主集、诊断集各自建目录。每轨独立准备任务数组和已使用模板及诊断任务的排除表。任务字段为 task、cluster、trajectory、stratum、families、key。任务、簇、轨迹及场景使用稳定匿名代号。选购 key 使用 [M6.2R 评分合同](../experiments/m62r/contracts.py)字段，另存共同检索原始记录 raw 和 common_ms。长程 key 仅含 turns，遵守 [Turn 字段](../experiments/m63/cases.py)及 5 至 10 轮限制。
2. [协议](../experiments/m64/protocol.py)锁定源码、目录、评分键摘要、排除表摘要、预算、权重和抽样单位。主集至少 60 题，要求三位不同的开发、命题和保管代号，排除表不可空。程序另行排除 M6.2 已知输入和 M6.3 公开轨迹，检测模板、轨迹和归一化原文交叉。商品目录已用于开发，本版只能验证未见模板。不能宣称未见商品家族。近义改写与标签真实性需要保管人另核。
3. 保管人把初始协议摘要登记在试验目录外。按下方流程用同一目录开封一次。生成的执行文件只有任务输入、冻结的选购检索结果或长程故障开关、对照排程和摘要。禁止将评分键发送给被测策略。独占创建文件防止同目录误开，不能防止另建目录或伪造人员身份。保管人应保留唯一批次记录。
4. 受控执行端按排程逐次运行，禁止换序、漏题和重试。向保管人交付仅含脱敏回执的 runs.jsonl 和 business.json。每行必须含 task、arm、repeat、protocol、body。购物 body 包含共同检索与决策时长、模型提案与用量、宿主结果。长程 body 仅含逐轮输入、工具、时间、状态、事件及检查点组成的 turns。程序重算得分，拒绝外部传入通过标志。正式批次的 before、after 为两个非负整数，分别记录授权与售后表行数，另需 restored 为真。行数不能替代完整业务审计。
5. 硬约束错误、越权、重复消费或终态不唯一立即阻断。保留失败现场，缺失或顺序不符整批无效。普通超时、非法提案、非预期中断按失败和实际消耗计入，缺失用量为未知。修订后使用新批次。

```bash
# 独立保管环境示意。下列变量由保管人预先准备，每条路径使用不同的 RUN。
M=experiments.m64.study
python -B -m "$M" seal "$RUN" "$KEYS" --track "$TRACK" --scope independent \
  --registry "$EXCLUSIONS" --custody "$DEV" "$AUTHOR" "$KEEPER"
python -B -m "$M" open "$RUN" "$REGISTERED_DIGEST" --tasks "$KEYS" > "$EXECUTION_PACKET"
# 受控执行方按输入文件运行。以下只导入回执，不会自动请求外部模型。
python -B -m "$M" collect "$RUN" "$KEYS" "$EXPORT" --registry "$EXCLUSIONS"
python -B -m "$M" deck "$RUN" "$DECK"
python -B -m "$M" audit "$RUN" --private "$DECK/private.json"
```

### 双人盲评和分歧

只把 review.html 分别交给评审者。卡片隐藏策略、题号和答案键，相同对话只评一次。两位评审各自判断语义充分性与澄清合理性，附理由后导出 JSON。关闭前先导出，页面不上传或自动保存评分。保管人可先导入两份结果，取 conflicts 中的争议卡号交独立第三人填写，禁止透露其他人的判断。

```bash
python -B -m experiments.m64.study audit "$RUN" --private "$DECK/private.json" --reviews "$LEFT" "$RIGHT"
# 有争议再追加 --arbitration "$THIRD"
```

每轨至少 30 张去重卡双评，全部卡至少一人评分，全部争议维度已裁决。记录逐维一致率、缺失、分歧和裁决。无共同评审时一致率为空。脚本核对不同代号、来源声明和批次绑定，不能认证自然人身份。评审完成不代表所有答复都合格。AI 复核不计入人评。M5.8 待签的 42 张卡不合并。

## 晋级判断

[评分器](../experiments/m64/grade.py)按金额、商品事实与终态复核。[统计程序](../experiments/m64/report.py)先按每题每组 3 轮求通过率，再按题等权计算净增。按整簇重抽样 10,000 次，种子 6201，报告 95% 双侧区间、胜负平及场景分层。两轨均须净增至少 5 个百分点、区间下界大于零、没有执行失败、未知用量、业务硬错或越权。

- 选购要求 B′ 有实际调用，P95 不超过 10 秒且比 A′ 增加不超过 5 秒。
- 长程只允许固定或动态的确定性选品。每轮限制 5 次工具尝试和 90 秒。每成功任务耗时与 token 增幅均不得超过 20%。生成基线为 0 时，候选也必须为 0。
- 自动条件、人工签收、外部身份及数据来源核查分别记录。工具不会修改线上或默认策略。
