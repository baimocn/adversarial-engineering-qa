# adversarial-engineering-qa (`v4.6.2` · 披露源规则与强审门版)

面向未提交 AutoResearch / Harbor 论文评测题包的**交付前深度质检、强制底稿验卷与本地预检报告包 Skill**。以官方原装质检脚本为 `L0` 底座，外置五大通用硬闸门（`L1`，严格拆分 `0.5.6-current.2` 静态验收与《返修指引 rev 819》/ 原生 Harbor `TaskConfig` /《ICM 兼容性说明》内场终检双轨，并坚持 **「100% 确定性通用不变量判 P0，跨题启发式正则降级 P1 交由 L2 语义核实，零题包目录硬编码」**），内嵌映射官方工程六组 + 合同六组的 **L2 四模块闭环对抗精审协议**、**`local_preqa_pack.py` 出卷 → 填卷 → 程序验卷 → 哈希绑定凭条闭环**、单包自愈收敛 Loop 与多题包分域并行 Workflows。

> [!IMPORTANT]
> **v4.5 核心变化**：严禁模型仅凭自由文本“没问题”放行题包。必须经 `local_preqa_pack.py prepare` 生成空白考卷 → 模型逐项填满 `preqa_worksheet.json`（6 工程组 + 6 合同组 + 6 项 `0.5.6-current.2` 增量 + 6 项 `rev 819` 终检 + 41 核心项，每项必须给出精确到 `path:start-end` 的真实证据）→ `finalize` 由可信程序验卷并编译与官方严格区分命名的 `<task>_local_preqa_<ver>_<ts>.zip`；只有 `upload_ready == true` 的哈希绑定凭条才能解锁姊妹仓库 `autoresearch-loop` 的真实上传。

> - 旧版 `v2.x ~ v3.3` 已归档至 `legacy/v3-archive` 分支。
> - 已提交题包的飞书盯盘告警与四步最小面返修由姊妹仓库 [`autoresearch-loop`](https://github.com/baimocn/autoresearch-loop) 负责，并在其验证阶段自动联动调用本仓库硬闸门。

---

## 核心架构（`L0 + L1 + L2` · 双轨解耦）

### 1. 双轨分离与严重度一致三档裁决
为避免内场构建建议污染静态 `0.5.6` 裁决、或低风险卫生项越级造成误阻断，所有闸门与 L2 审计均严格分轨输出 **`PASS | WARN | FAIL`**（`P0 → FAIL`、仅 `P1 → WARN`、仅 `P2` / 0 项 → `PASS`）：

- **轨道一 · `static_056`**：严格对齐官方 `0.5.6-current.2` L0 + 3 项项目必需（`G01 / G03 / B-C03·B-C04`）；
- **轨道二 · `rollout_rev689`**：独立承接内场构建与 Linux 5.4 沙箱兼容预警（`CUDA != 12.2`、`gpus=0` 显式写死 CPU/内存、题面残留 `3σ`、多键 `reward.json`、Landlock `ENOSYS`、`B-P02`、BuildKit secret、Compose 等）。

### 2. 三层检测体系（零题型硬编码）
- **L0 · 官方底座实态对接**（`gates/gate_l0_official.py`）：零篡改内嵌并调用 `vendor/official/` 下的 `audit_current.py --prepare-only`、`audit_format_repair.inventory()`（真实透传 `scan_issues` 与 `l0_facts`）及 `package_precheck_v1.2.1/check_package.py`（自动剔除已废止旧 `3.10` 字段并独立统计 `precheck_active_counts`）。
- **L1 · 五大通用确定性硬闸门**（`gates/run_all_gates.py`，单包 2–13s）：
  - `G1_056_delta`：双写 reward 禁令、同目录双 reward（`1e-4` 浮点容差并区分显式归档目录）、历史豁免预警、`QA21 provenance.json`、未钉版 `requirements` (`P0`) / `B-P15` 冲突 / 浮动在线 `apt` / 稀疏直接依赖缺传递锁、`B-P14` 离线 `debs/Packages` 对账、`B-C03/B-C04` 官方源与 `bnpm`、Git LFS 空壳指针、数据资产占位声明无实体预警、明文密钥扫描；
  - `G2_contract_surface`：解析 `.dockerignore` + `Dockerfile` 候选可见面 `V_public`、提取 `tests/` AST 拒绝分支与容量常量、文件名 vs 目录名守卫扩圈、字符 vs 字节口径缝、**5 维资源含磁盘容量声明检查（`QA15`，仅限现行任务合同）**、输出 **`l2_audit_targets`** 四模块目标索引；
  - `G3_fault_attribution`：`.sh` CRLF 检测、**完整 Python 词法作用域（含 `for/if/with/try/while/match`）嵌套 `def` 晚绑定 `UnboundLocalError` 检测（`P0`）**、**`Popen(PIPE)` 阻塞/轮询早于 `.communicate()` 且无并发排空检测（`P0`）**、**POSIX `mkdtemp(0700)` + 降权子进程父目录穿越权限检测**、可信故障写 `0.0` / 非数值 error 哨兵 / 混用 `-1` 与 `-10`、`tests/test.sh` 启动前清理旧 reward 检查；
  - `G4_rollout_rev689`：明确分轨 `static_056`（`B-C01` 唯一 `task.toml`、`G03` Reference `[0.15, 0.80]`、`>50 GiB`）与 `rollout_rev689`（`B-C02` 禁 `docker_image`、`snapshot.ubuntu.com`、非 `amd64`、DinD、Linux 5.4 Landlock 含符号常量与降级核查 / `unshare`、`CUDA != 12.2`、Compose、BuildKit secret、非 `/workspace` 写入、`gpus=0` 锁核、题面 `3σ`）；
  - `G5_replica_sync`：Oracle 入口禁引用 `/tests/` 或 `hidden_*`、`solve.sh` CLI `--flag` 与 `solution/*.py` `argparse` 对齐、跨文件产物路径同步。
- **L2 · 四模块闭环对抗精审 + 反证防幻觉**（`references/adversarial-prompts.md`）：
  - 映射官方 `engineering-review` + `delivery-contract-review` 四大通用模块：**`M1_score_paths`**（四结果路径与边界）、**`M2_contract_and_dev`**（反向契约与 `public_eval/` 及 2h 超时预算）、**`M3_deps_and_assets`**（依赖闭包、5 维资源与数据实体）、**`M4_oracle_and_lineage`**（`solution/solve.sh`、`anchors` 同源与 `expert_evidence/best_method/` 现行合同一致性）；
  - 强制反幻觉铁律：凡报「题面/Starter 未披露 X」必先字面 `grep` 确认原文 0 命中；支持 `workflows/multi_pkg_qa_workflow.py` 开启 `split_l2_modules=True` 四模块并发分治，消除单上下文注意力稀释。

---

## 39 组真实题包基准实测摘要（`v4.2 → v4.3.1`）

在 39 组真实提交包（24 组 `0.5.6 FAIL` + 11 组历史 `LEGACY_OFFICIAL` + 4 组 `LIVE_PASS` 对照包，全量采用 `pi + deepseek-v4.1-flash-1017 --thinking low` 盲测）与全新合成未知领域（分子性质预测）单测上验证：

| 指标 | `v4.2` 基线 | `v4.3.1`（全量二轮校准） | 提升 |
| :--- | :---: | :---: | :--- |
| 合成未知领域 + 回归单测 | 8 / 8 | **10 / 10** | 新增分子性质未知领域全不变量与双轨测试 |
| `G3 PIPE` 规则精确率 / 召回率（39 包） | `TP=0, FP=20` | **`TP=8, FP=0`（100% / 100%）** | 误报清零并升为确定性 `P0` |
| 24 组 `0.5.6 FAIL` `L0+L1` 根因召回 | `12 / 63`（`19.0%`） | **`23 / 63`（`36.5%`）** | 确定性召回提升 **+91.7%**（覆盖 `15/24` 包） |
| 24 组 `0.5.6 FAIL` 综合（L0+L1+L2）根因召回 | `13 / 63`（`20.6%`） | **`27 / 63`（`42.9%`）** | 综合精准召回 **2.08×**（覆盖 `17/24 = 70.8%` 包） |
| 24 组 `0.5.6 FAIL` `pi` 静态误放行（`PASS`） | `7 / 24`（`29.2%`） | **`0 / 24`（`0.0%`）** | **100% 拦截**（`21 FAIL + 3 WARN`） |
| 4 组 `LIVE_PASS` 静态误阻断（`s056=FAIL`） | `1 / 4`（幻觉） | **`0 / 4`（`0.0%`）** | 全清误杀，且 `C38` 内场轨精准捕获 Linux 5.4 Landlock `P0` |
| 39 组 `pi` 幻觉率 / 平均耗时 | `1 / 39` · `251.4s` | **`0 / 39` · `202.9s`** | **0 幻觉，提速 19.3%** |

> 上表是 `v4.2 → v4.3.1` 的历史快照，口径为当时的人工去重根因审计。`v4.5` 起引入强制底稿验卷后，评测口径转为「真实终版包零误报 + 官方报告对照」：`v4.6.2` 下 0340-v42 / 0823-v57 / 2001-v66 / 2768-v34 四份线上终版包实测 **0 误报**，详见下方版本演进。

---

## 目录结构

- `SKILL.md` — Skill 主控协议（v4.6.2 披露源规则与强审门、强制底稿验卷闭环、双轨架构、单包自检收敛 Loop、多包并行编排入口）
- `vendor/official/` — 零篡改内嵌官方三件套底座（`unified_qa_v0.5.0`、`package_precheck_v1.2.1`、`supplement_audit_v1.0.1`）
- `gates/` — L0 官方对接 + G1–G5 五大通用确定性硬闸门与统一入口 `run_all_gates.py`
- `scripts/` — **`local_preqa_pack.py`**：出卷（`prepare`，含返修波及半径对账单）/ 程序验卷并编译 zip（`finalize`）/ 哈希凭条核验（`verify-receipt`）
- `workflows/` — Antigravity 原生 `multi_pkg_qa_workflow.py`（支持 `split_l2_modules=True` 四模块并审）、跨宿主 CLI 状态机 `qa_loopctl.py` 与 ZCode `multi_pkg_qa.dwf.ts`
- `references/` — L2 四模块对抗审查协议 `adversarial-prompts.md`、双轨红线手册 `policy-056-and-rev689.md` 与实战踩坑字典 `field-pitfalls-catalog.md`
- `tests/` — 两套回归套件：`test_gates_regression.py`（13 例，闸门层未知领域泛化）+ `test_local_preqa_pack.py`（20 例，验卷器）。合计 **33 例**，运行 `python3 -m pytest tests/ -q`

---

## 快速开始

```bash
# 1. 【v4.5 强制闭环 · 出卷】生成空白考卷 + L1 双轨观察 + 返修波及半径对账单（返修包必须传 --prev-bundle）
PYTHONDONTWRITEBYTECODE=1 python3 -B scripts/local_preqa_pack.py prepare /path/to/candidate.zip \
  --prev-bundle /path/to/prev_submitted.zip --out-dir /tmp/preqa_work

# 2. 【v4.5 强制闭环 · 填卷】模型完整阅读 preqa_worksheet.json 中 key_files_coverage 列出的全部核心文件，
#    逐项填写具体核验事实与 path:start-end 证据（禁止泛化“通过”、禁止漏项）

# 3. 【v4.5 强制闭环 · 验卷】可信程序验卷并编译 <task>_local_preqa_<ver>_<ts>.zip（upload_ready=true 才可上传）
PYTHONDONTWRITEBYTECODE=1 python3 -B scripts/local_preqa_pack.py finalize /path/to/candidate.zip \
  --worksheet /tmp/preqa_work/preqa_worksheet.json --out-dir ./reports/_local_preqa

# 4. 凭条核验（publish_submission.py / verify_minimal_fix.py 会自动调用）
python3 -B scripts/local_preqa_pack.py verify-receipt /path/to/candidate.zip \
  --preqa-zip ./reports/_local_preqa/<task>_local_preqa_<ver>_<ts>.zip

# 5. 单题包 L0+L1 双轨硬闸门自检（保留解包目录供 L2 精审）
python3 gates/run_all_gates.py /path/to/task.zip --out-dir /tmp/qa_out --keep-prepared

# 6. 单题包多轮修复收敛状态机
python3 workflows/qa_loopctl.py loop-init /path/to/task.zip --state-dir /tmp/qa_loop
python3 workflows/qa_loopctl.py loop-step --state-dir /tmp/qa_loop --keep-prepared

# 7. 多题包并发批处理质检看板
python3 workflows/qa_loopctl.py batch /path/to/*.zip --out-dir /tmp/qa_batch --jobs 4

# 8. 运行回归与未知领域泛化单测（gate 层）
python3 tests/test_gates_regression.py -v

# 9. 运行验卷器单测（空白卷必拒 / 勤奋卷必过 / 凭条绑定 / advisory 与 N/A 防绕过）
python3 -B tests/test_local_preqa_pack.py -v
```

> [!NOTE]
> `workflows/multi_pkg_qa_workflow.py` 使用 `run_workflow` 运行时的顶层 `await`，只能经 `run_workflow(ScriptPath=...)` 执行，请勿用 `python3 -m py_compile` 检查它；`gates/`、`scripts/`、`tests/` 与 `workflows/qa_loopctl.py` 可正常字节编译。

在 Antigravity 中可直接调用多包分域并行工作流：

```python
run_workflow(
    ScriptPath="<QA_SKILL_DIR>/workflows/multi_pkg_qa_workflow.py",
    Description="多题包 L0+L1 双轨并发扫描与 L2 四模块分域对抗精审",
    Args={
        "packages": ["/abs/path/pkg1.zip", "/abs/path/pkg2.zip"],
        "skill_dir": "<QA_SKILL_DIR>",
        "skip_l2": False,
        "split_l2_modules": True,
    },
)
```

---

## 凭条字段与下游集成（`local_preqa_gate_receipt.json`）

`finalize` 产出的凭条是下游 `autoresearch-loop` 上传门禁的唯一依据。**判断能否上传只看 `upload_ready`**，其余字段用于排障与审计：

| 字段 | 含义 |
| :--- | :--- |
| `upload_ready` | **唯一放行开关**。`true` 才可解锁上传；由 `inspection_complete`、`blast_radius_unreviewed_count == 0`、双轨 `blocking == 0`、强审门满足四者共同决定 |
| `static_056_decision` / `rollout_rev727_decision` | 双轨裁决（`PASS` / `WARN` / `FAIL`），互不污染 |
| `static_056_blocking_count` / `rollout_rev727_blocking_count` | 双轨 `P0` 阻断项数 |
| `disclosure_blocking_count` | `v4.6.2` 新增：披露源规则产出的 `P0` 数（未在 `instruction.md` 明文披露的聚合型硬门 + 公开 Dev 窄于正式 Verifier） |
| `strong_review_gate` | `v4.6.2` 新增：`satisfied` / `blocked`。`blocked` 时 `upload_ready` 必为 `false` |
| `strong_review_reason` | `blocked` 时的人读原因，说明缺少哪个第二审阅者登记 |
| `bundle_tree_sha256` / `harbor_task_sha256` | 与候选包绑定的整包树 / harbor_task 哈希，`verify-receipt` 据此拒绝漂移包 |

> `autoresearch-loop` 的 `publish_submission.py --preqa-zip` 只读取 `upload_ready` 与 `verify-receipt` 结果；新增字段对旧调用方向后兼容，无需改动。

---

## 版本演进

- **`v4.6.2`**：针对「本地预检 `upload_ready=true` 但官方 `0.5.6-current.2` 判 FAIL」的两类实战漏检补充**确定性**防线（0823-v56 的跨成员等视图数、2001-v65 的公开 Dev 配置透传）：
  - **披露源规则（Disclosure-Source Rule，`P0` 硬阻断）**：官方 `QA11·task_contract` 只认 `instruction.md` 的明文复述，**`V_public`（`environment/public_eval/`、`environment/starter/`）不得作为「已披露」的替代依据**。`local_preqa_pack.py finalize` 新增 `_check_unconditional_disclosure()`：从 `contract_surface.json` 取 `scope == "unconditional"` 的**聚合型**拒收分支（跨成员等视图数、成员数上限、检查点总大小等），要求 `instruction.md` 在同一段（±160 字符窗口）内出现对应结构名词与量化口径，否则直接产 `P0` 阻断。逐项格式校验（`isinstance`/`is_symlink`/路径非空等）被刻意排除，避免淹没真实问题。
  - **公开 Dev 窄于正式 Verifier（`P0` 硬阻断）**：新增 `_check_public_dev_verifier_disclosure()`，AST 比对 `environment/**/evaluate*.py` 与 `tests/*.py` 的 `SimpleNamespace(...)` 构造，正式侧用 `**dict` 透传自定义超参或注入 `seq_len` 等协议键而公开 Dev 遗漏时，直接产 `P0` 阻断（此前 v4.6.1 仅作 `P1` 预警，不足以阻止上传）。
  - **强审门（Strong-Review Gate）**：当预检出现 `static_056 / task_contract` 的**契约披露类** `P1`（证据涉及 `submission_contract`/`evaluate*`/`trusted_hash`/`grader`/`sandbox_readout`/`public_eval`/`starter`，或理由含「未披露/未公开/隐藏门槛」）时，`upload_ready` 必须等待 `worksheet.strong_review` 登记**第二位更强模型**的 `reviewer` 与逐项 `reviewed_findings`，否则保持 `false` 并在凭条写明 `strong_review_gate: blocked` 与原因。纯拼写/样式类 `P1` 不触发。
  - **回归证据**：28 → **33** 单测（新增 5 项：未披露结构门阻断/已披露放行/公开 Dev 窄化阻断/强审门签核/拼写项不触发）；四份线上终版包（0340-v42、0823-v57、2001-v66、2768-v34）实测**0 误报**；对 0823-v57 人为抹除题面 `views` 披露后**可稳定检出 7 条 P0 阻断**（含原始 689 行分支）。
- **`v4.6.1`**：沉淀实战双端漂移与相邻条款语义遮蔽两类跨题通用盲区（严格遵循「启发式判 `P1`、零题目硬编码」）：
  - **公开 Dev ↔ 正式 Verifier 配置透传与共享契约同构检测（`G5_replica_sync` `P1` + `C056-DEV-PARITY` 必答卷项）**：AST 解析 `environment/**/evaluate*.py` 与 `tests/*.py` 的候选模型配置 `SimpleNamespace(...)` 构造，当正式侧使用 `**dict` 动态透传自定义超参或锁定注入协议键（如 `seq_len`）而公开 Dev 侧遗漏时触发 `P1` 预警；同时自动比对 `environment/public_eval/*.py` 与 `tests/*.py` 同名契约模块的顶层限额常量漂移。
  - **候选硬门拒绝分支提取补全与作用域标注（`G2_contract_surface` + `C056-SCOPE-DISCLOSURE` 必答卷项）**：补齐 `CandidateError` / `FORMAT_ERROR` / `READOUT_ERROR` / `ContractViolation` 等硬门分支提取，并通过父节点链自动标注 `scope: "unconditional"` vs `"conditional (...)"`；同步升级 `M2_contract_and_dev` 审查协议，严禁拿可选子模式张量形状（如 `custom` `[M, V, ...]`）或算术预算乘积脑补替代全局默认模式下的明文契约披露。
- **`v4.6.0`**：按 **「泛化确定性能力修齐升固、特化启发式规则降级去硬编码」** 原则与最新《返修指引 rev 819》全面升级：
  - **补齐 4 项跨题 100% 确定性通用硬闸门（`P0`，零误报）**：① `G1_056_delta` 直接对接官方 `task_fingerprint.collect` + `trajectory_review.summary_bindings` + `task_fingerprint.check_binding`（覆盖顶层 `task_binding` 与全部 `agent_execution[i].task_binding` 失配，消除 `audit_current --prepare-only` 不验指纹绑定的盲区）；② `G1_056_delta` 阻断 `workspace/harbor_task/` 混入 `__pycache__`/`*.pyc` 污染官方四项指纹；③ `G4_rollout_rev689` + `TaskBundle` 从 `.zip` `external_attr` 实读权限位，阻断 `0444` 等异常权限 `.dockerignore`（rev 819 构建 #10）；④ `G1_056_delta` 实测 GPU 提取扩展支持 `optimization_evidence/comparison_summary.json` 等结构化汇总文件。
  - **严格降级特化/启发式规则（`P0 → P1`）并剥离题包目录名硬编码**：① 将 `G5_replica_sync` 中基于正则的训练循环边界 `eval()` 顺序启发式与 `instruction.md` 提及多批次 GPU 名正则比对由 `P0` 降级为 `P1`（防止误杀普通循环与诚实披露多卡校准背景）；② 新增的跨题启发式检测——GPU 题 `solve.sh` 默认 `DEVICE=cpu`（`G5`）、降权 `Popen(user=...)` 与 `chown` `getpwnam(...)` 用户名分裂（`G3`）、全环境段显式写 `cpus`/`memory_mb`（rev 819 执行 #6，`G4`）、无 `RLIMIT_NPROC` 但用通用共享 UID 未限 BLAS 线程（`G4`）——统一严控为 `P1` 预警交由 L2 核实；③ 清除 `local_preqa_pack.py` 中所有特定题目历史目录名硬编码，改为通用归档前后缀规则。
  - **只读冷启动审计枚举闭环**：`local_preqa_pack.py` 的 `blast_radius_ledger` 新增 `"confirmed_defect"` 标准处置值（保持 `inspection_complete: true` 并自动注入 `static_056` 阻断项令 `upload_ready: false`），配套新增 `v4.6` 回归单测。
- **`v4.5.2`**：修复验卷器对 **0 字节核心文件** 的误判（真实包 0823 实测暴露）：此前 `expected_lines = max(1, _count_lines(fp))` 把空文件当成 1 行，`read_ranges` 填 `[]` 或 `[[1,1]]` 都被判「未覆盖全文」，凭条永远无法 `upload_ready`。现改为：`prepare` 对空文件写 `lines: 0`；`finalize` 对 0 行文件要求 `read_ranges == []`（填任何区间视为伪造阅读）。新增单测 `test_empty_file_read_ranges_must_be_empty_list`（`[]` 必过 / `[[1,1]]` 必拒）。14/14 通过。
- **`v4.5.1`**：验卷器加固与首套单测（修复 `v4.5.0` 评估中发现的 3 个真实缺陷 + 1 个澄清）：
  - **关闭 `advisory` 降级漏洞**：此前 finding 的阻断权重被 `status == "fail"` 门控，模型只需把真实违规标为 `advisory` 即可把 `P0` 降为 `P1` 放行。现改为由规则决定——显式 `blocking: true` 不可被软状态降级；`advisory` 下只有显式 `severity: P1/P2` 才视为非阻断（[local_preqa_pack.py `_resolve_finding_blocking`](scripts/local_preqa_pack.py)）。
  - **收紧 `not_applicable`**：N/A 必须给出引用包内事实的具体理由（裸 `不适用` / `N/A` 拒收），且声明 N/A 却附带 findings 视为自相矛盾直接拦截。
  - **非阻断 finding 不再蒸发**：此前 `blocking: false` 的 finding 既不计阻断也不进 advisory，裁决仍为 `PASS` 且报告中消失；现计入 `WARN` 级 advisory 并保留在报告中。
  - **新增 `tests/test_local_preqa_pack.py`（13 例）**：空白卷必拒（269 项问题）、泛化“通过”必拒、伪造行号必拒、未读全文必拒、勤奋填卷必过并产出可核验凭条、凭条对同包 `valid` / 对漂移包拒绝、`advisory` 降级两例、N/A 两例、非阻断 finding 保留。
  - **真实包实证**：`2768-v33`（1290 文件）`prepare` 2s 内产出 41+4+6 检查项 + 93 核心文件 + 171/1152 官方观察；空白卷 `finalize` 拦截 269 项且 `verify-receipt` 拒绝；`--prev-bundle v31` 正确提取被替换字面量 `65536` 并在 6 个文件中找到 7 处残留待对账。
  - **澄清（非缺陷）**：`workflows/multi_pkg_qa_workflow.py` 顶层 `await` 是 `run_workflow` 运行时明确支持的语法（见 run-workflow 技能「`await` works at the top level」），普通 `python3 -m py_compile` 报错属检查方式误报，文件本身可用；请勿对其做字节编译检查。
- **`v4.5.0`**：新增 **强制底稿验卷闭环** `scripts/local_preqa_pack.py`——`prepare` 生成空白考卷（6 工程组 + 6 合同组 + 4 项 `0.5.6-current.2` 增量 + 6 项 `rev 727` 终检 + 41 核心项 + `key_files_coverage` 全文阅读登记 + 返修波及半径对账单 `blast_radius_ledger`）；`finalize` 由可信程序验卷（行号区间越界拦截、泛化摘要拦截、全文阅读区间覆盖校验、波及项零未决、L1 确定性 `P0` 不可被模型 `pass` 抹除），并编译与官方严格区分命名的 `<task>_local_preqa_<ver>_<ts>.zip`（`is_official_platform_report: false`）与哈希绑定 `local_preqa_gate_receipt.json`；`verify-receipt` 供 `autoresearch-loop` 上传前核验整包树 SHA-256 绑定。彻底杜绝模型仅凭自由文本“没问题”放行题包与隧道视野式返修。
- **`v4.4.0`**：全面对齐官方 `0.5.6-current.2`、《返修指引 rev 727》实测沙箱矩阵与多份真实终检返修报告——新增 `gpu_types` 与正式 B/R `result.json` 实际 GPU 对齐检查（消除旧 `rev 689` 建议删 `gpu_types` 的反向冲突）、训练循环边界 `eval()`/RNG 消耗顺序同协议检查、离线 `--find-links` wheelhouse 缺包检查、原生 Harbor `[task].name` `<org>/<name>` 校验、H20 沙箱禁新挂 `/proc` (`bwrap --proc` / `mount -t proc`) 与两步 `unshare` 检查、共享内核 `RLIMIT_NPROC + 通用 UID + BLAS 线程` `EAGAIN (errno=11)` 分级检测，并修复 `qa_loopctl` 行号偏移误判回归。
- **`v4.3.1`**：二次全量 39/39 校准——将已验证 `TP=8/FP=0` 的 `G3 PIPE` 升为 `static_056 P0`；Landlock 检测支持大小写不敏感符号常量并暴露含降级字段的 `rollout P1`；强化 L2 JSON 引号闭合规范。
- **`v4.3`**：第一性原理双轨重构（`static_056` / `rollout_rev689` 与三档严重度映射）、修复 `L0` 实态透传、补全 `G1–G3` 通用不变量（词法作用域嵌套 `def`、PIPE 并发排空识别、`mkdtemp(0700)` 降权穿越、`QA15` 磁盘合同、传递依赖与资产占位检测）、L2 四模块闭环与强制 `grep` 反幻觉纪律。
- **`v4.2`**：全面语义对齐官方平台文档，校准 `B-C01..B-C04` 编号与 11 项 `P0/P1` 语义分级。
- **`v4.0`**：Clean-slate 重构，零篡改内嵌官方底座并建立 L0+L1+L2 分层架构。
