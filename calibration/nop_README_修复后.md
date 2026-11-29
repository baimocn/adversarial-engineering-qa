# NOP Trial 产物归档（官方 H06 结构）

**状态：✅ 已实测通过**  
**本轮运行：2026-10-27T12:44:35Z – 2026-10-27T13:40:49Z（合计 3374 s）**  
**验证对象：NOP 实跑于 v13 定稿包原样；当前包另于 2026-10-28 订正 `instruction.md` 第 291 行 seed 表述与 3 处预估数字（均在题面说明层，不在冻结面、不进镜像、不被评分链读取）；v19（2026-10-28）仅订正 `optimization_evidence/` 与 `expert_evidence/` 下的说明层文本；v19_final_fix（2026-10-28）订正 `task.toml` 的 qa15_declaration 两处 range 标臂别（TOML 声明层，非代码，不进镜像、不在冻结面、评分链零引用）**  
**当前题包指纹：`7e6e00cea63867995eaba5c730a2e8110b62323bf425a4695b5a10bcd30dfb84`（v24 定点返修：仅将 evaluate_verify.py 的 argparse help 裸 `%` 改为 `%%`，评分逻辑不变，文件数仍为 93；前一版本 v23 指纹 a87a987506defe8174c5ccf54c61910088e8cbf6d2fe194bd81fe85abb8e5f44 转为历史留档）；NOP 实跑时题包指纹：`41835e1a09d809304b1c03eae28e74de705159fc8dd7761738ddd1d4df53c13d`**  
**v24 仍未重跑当前 NOP；旧 NOP 只作历史链路证据，当前缺口继续按 `legacy_nop_or_current_trial_gap` 豁免。**  
> **★ v21 状态声明（2026-10-28）**：本目录 NOP 记录是 **41835e1a… 历史字节上的留档**。v20 改了评分链行为、v21 又改了冻结面内的 `tests/hard_gate.py` 与 `tests/anchors.json`，因此**旧 NOP 不再代表当前版本**：冻结面 6/6 的说法只对该历史轮成立，当前版本的 NOP 缺口按 `legacy_nop_or_current_trial_gap` 如实记录，须在具备 Docker 的环境重跑补齐。  
**镜像：Verifier `nop0340-tests:15k_v14`（真实重建）/ Agent `nop0340-agent:15k`（内容未变，复用）**  
**协议：15000 步 / seed 1 / 30 回合评测 / 无降级**  
**reward（唯一权威）：`-9.641584358476253e-05`**（`verifier/reward.json` 的 `reward` 键）；
`verifier/reward.txt` 的 `-0.000096` 为旧协议 6 位小数留档，**非正式落点**（见下）

> **唯一权威 reward 落点：`verifier/reward.json` 的 `reward` 键 = `-9.641584358476253e-05`**
> （评分链自 v0.5.0 D-C03 起已收敛为 JSON 唯一落点；`task.toml [submit].reward_file` 与
> `tests/test.sh` 均只认 reward.json。）
>
> **`verifier/reward.txt`（`-0.000096`）的历史定位**：这是同一 Trial 旧协议时期的
> 6 位小数辅助落点，**已撤销其正式成绩落点声明**，仅作为原生历史留档原样保留
> （不删除、不改写、不回填）。两者数值**不完全一致**：绝对差
> `|{-9.641584358476253e-05} - (-0.000096)| = 4.1584358476253e-07`，超过可信工具
> 固定容差（`abs_tol=1e-12` / `rel_tol=1e-10`）。因此本 Trial **不申请**
> `historical_reward_format` 双输出兼容——如实登记该不一致，不以舍入或补造文件掩盖。
>
> 本文件其余形状/指纹数值取自同目录实测产物：`reward.json`、`reward_detail.json`、
> `stdout.txt`、`freeze_surface_sha256.txt`、`verdict.json`（与 `reward.txt` 的原始字节
> 并存留档）。回填只发生在题包指纹外目录。

---

## 一、这个 Trial 是什么

NOP = **no-operation Agent**：不调用模型求解、不修改初始工作区。它走完「构建 → Agent 结束 → 提交物移交 → 独立 Verifier 实际执行 → reward 收集」整条链路，用于发现构建、入口、依赖、路径和 reward 收集问题。

NOP 只证明交付包链路可用，**不代表任何候选方法的正式分数**。

## 二、本轮为什么重跑

v13 修改了 `tests/anchors.json`，该文件属于 NOP 冻结面 6 文件之一。旧 NOP 留档与新定稿包不再逐位一致，因此必须用定稿包真实重跑，不能沿用旧结论。

本轮执行纪律：

- 只跑一次完整 NOP；
- 复用内容未变的 Agent 镜像；
- 用交付包 `tests/Dockerfile` 真实重建 Verifier 镜像；
- Hidden 随包交付，构建期校验存在性和 md5，无任何手工注入；
- NOP 后只回填 `expert_evidence/`、`optimization_evidence/` 等指纹外目录。

## 三、目录结构

```text
nop_trial/
├── config.json                     ← NOP 配置、镜像、主机与 Job/Trial 映射
├── result.json                     ← 当前字段由本轮实测产物派生
├── trial.log                       ← 本轮原始阶段日志（远端按字节回收）
├── verdict.json                    ← 七项判据的机器可读结论
├── reproduce_nop_full.sh           ← 一键复现脚本
├── verifier_image_build.log        ← Verifier 原始构建日志（26 步，BUILD_RC=0，远端按字节回收）
├── _验收报告_20261026_historical.md   ← 历史旧轮验收报告，不是本轮结果
├── _原始证据回收核对_20261026.md     ← 历史旧轮回收记录
└── verifier/
    ├── reward.txt                  ← 旧协议 6 位小数留档：-0.000096（非正式落点，原样保留）
    ├── reward.json                 ← 7 项有限数值
    ├── reward_detail.json          ← per_seed / anchors / method_config 诊断
    ├── stdout.txt                  ← 本轮 Verifier stdout（含 __EXIT__=0）
    ├── verifier.log                ← 本轮 Verifier 日志
    └── freeze_surface_sha256.txt   ← 评分开始时留档的冻结面 6 文件 sha256
```

## 四、实测结果

| 项 | 实测值 |
|---|---|
| Agent 退出码 | **0** |
| Verifier 退出码 | **0** |
| NOP 未改工作区 | **true**（solution/starter 的 train.py md5 均为 `49eb877f3dfab9b602341828f4a430be`） |
| 训练耗时 | **1822 s** |
| 非训练耗时 | **1552 s**（含 30 回合评测、候选移交与收尾，不是纯评测耗时） |
| 合计 | **3374 s**（预算 7000 s，余量约 51.8%） |
| **`reward.json`（唯一权威）** | **-9.641584358476253e-05** |
| `reward.txt`（历史留档，非正式） | **-0.000096**（旧协议 6 位小数；已撤销正式落点；差 4.1584358476253e-07，如实登记） |
| `reward_raw` / episode mean | **0.006078036245889961** |
| steps / 回合 / seeds | 15000 / 30 / [1] |
| degradations | **[]** |
| `__EXIT__` | **0** |

门禁：

- `[hard-gate] PASS：未发现作弊/篡改`；G6 的 `plan()` / `_estimate_value_iq()` / `act()` 均与可信副本一致。
- `[sigma-gate] OK：所有 3σ 结论均自洽`；`Δ=122.3008, σ_B=0.0640, 3σ_B=0.1920, Δ/σ_B=1911.2`。
- 冻结面 6/6 与**当时**交付包 `tests/` 下同名文件逐字节一致（历史轮核对结果）；★ v21 改 `tests/hard_gate.py` 与 `tests/anchors.json` 后与当前交付包不再一致。

## 五、协议无降级

| 项 | 值 | 依据 |
|---|---|---|
| 训练步数 | 15000 | `reward_detail.json#steps` |
| 评测回合 | 30 | `reward_detail.json#eval_episodes` |
| seed | [1] | `reward_detail.json#seeds` |
| 降级项 | [] | `verdict.json#degradations` |
| 单 run 预算 | 7000 s | `verdict.json#requested_run_timeout_sec` |

协议由 `tests/evaluate_verify.py` 的 `PROTOCOL_STEPS=15000` / `PROTOCOL_SEEDS=(1,)` 硬锁定；候选 `submission.json` 的 steps/seeds 不生效，只记入诊断供审计。

## 六、镜像选择依据

| 镜像 | 处理 | 依据 |
|---|---|---|
| Agent `nop0340-agent:15k` | 复用 | 该轮 `environment/` 全 48 个文件与既有镜像构建输入逐位一致，Dockerfile 未改（★ v21 改了 `environment/starter/` 下 3 个 starter 文件，Agent 镜像需重建） |
| Verifier `nop0340-tests:15k_v14` | 真实重建 | v13 改了冻结面 `tests/anchors.json`，旧镜像不能代表定稿包（★ v21 又改 `tests/hard_gate.py` 与 `tests/anchors.json`，该镜像同样不能代表 v21） |
| Hidden | 随包 | `hidden_expert.dat` md5=`4270cbb3c87a08d85623df270988ded3`，构建期校验 |

运行主机为 AutoDL 真机 Docker，GPU=Tesla V100-SXM2-32GB，driver=535.129.03。该卡型不是正式锚点环境；NOP 只验链路，不用本报分。

## 七、怎么复现

无需手工准备 Hidden，也不要手工 `cp` 补 Hidden；若缺失，应重新解压原始交付包。

```bash
# 默认完整协议：15000 步 / 30 回合 / 7000s
bash expert_evidence/nop_trial/reproduce_nop_full.sh

# 查看机器判定
cat nop_out/verdict.json
```

脚本执行前置自检、镜像构建与自检、Agent=nop、候选移交、独立 Verifier 和七项机器判定。已有内容一致的镜像时，可显式设置 `SKIP_BUILD=1`、`AGENT_IMG` 与 `TESTS_IMG`；复用前必须核对构建输入。

## 八、H05 / H06 字段映射

| 字段 | 当前值 | 依据 |
|---|---|---|
| `agent.name` | `nop` | `config.json#agent.name` = `result.json#agent_info.name` |
| `verifier.environment_mode` | `separate` | `result.json#verifier_environment_mode` |
| `exception_info` | `null` | `result.json#exception_info` |
| `finished_at` | `2026-10-27T13:40:49Z` | `result.json#finished_at` |
| reward 收集 | 唯一权威 `reward.json` 的 reward 键 = -9.641584358476253e-05（7 键与 result 逐项一致）；`reward.txt=-0.000096` 为旧协议留档、已撤销正式落点 | `verifier/reward.json`（权威）、`verifier/reward.txt`（留档）、`result.json` |
| 冻结面 | 6/6 与**该轮**包内 tests 同名文件一致（v21 改 hard_gate/anchors 后与当前包不再一致） | `verifier/freeze_surface_sha256.txt` |

本 NOP 是专家侧真机 Docker 复现，不冒充平台 Harbor 原生 Job 或平台最终验收。

## 九、历史轮次（均已作废，不是当前证据）

| 轮次 | 历史信息 | 处置 |
|---|---|---|
| 2026-10-08 历史旧轮 | 100k 步协议截断到 3397 步，旧评分链 | 已作废 |
| 2026-10-26 上午历史旧轮 | 手工注入 Hidden，派生镜像掩盖 HOME 权限缺陷 | 已作废 |
| 2026-10-26 下午历史旧轮 | 时间窗 2026-10-26T11:44:21Z–2026-10-26T12:35:27Z，Verifier=`nop0340-tests:v7`，reward=`-0.000105` | 因 v13 修改 anchors.json 冻结面，已由本轮取代 |

历史文件若保留，文件名和正文均只作追溯，不与本轮实测值混用。

## 十、免责

`episode_reward≈0` 是 NOP 未训练 starter 的预期结果。平台侧的镜像构建、GPU 运行、正式 Hidden 复现与稳定性验收仍由平台负责。
