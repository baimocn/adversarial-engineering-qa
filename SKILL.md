---
name: adversarial-engineering-qa
description: 面向未提交 AutoResearch/Harbor 题包的交付前深度质检、强制底稿验卷与区分命名本地预检 zip 报告生成 Skill（v4.6.2）。以官方质检底座与五大外置双轨硬闸门（0.5.6-current.2 静态 + rev 819 动态终检，严格区分泛化确定性 P0 与启发式 P1 预警）为基础，强制模型通过 `local_preqa_pack.py` 完成 6 工程组 + 6 合同组 + 41 核心检查项 + 返修波及半径对账单的正向证据填空与程序验卷，输出与官方严格区分命名的 `<task>_local_preqa_<ver>_<ts>.zip` 报告包与上传准入凭条。
---

# AutoResearch 交付前深度质检、强制底稿验卷与本地预检报告包（v4.6.2）

本 Skill 专用于**题包提交至平台前的全量攻防自检、强制正向底稿验卷与本地预检 `.zip` 报告生成**（已提交题包的飞书盯盘告警与四步返修重传协同使用 `autoresearch-loop`，并在上传前强制核验本 Skill 产出的 `local_preqa_gate_receipt.json` 哈希绑定凭条）。

> **路径与命名隔离铁律**：
> 1. 下文中的 `<QA_SKILL_DIR>` 指**当前这份 `SKILL.md` 所在的绝对目录**。
> 2. **严禁与平台官方报告混名**：所有本地预检压缩包必须命名为 `<task_id>_local_preqa_<ver>_<timestamp>.zip`，包内条目统一使用 `local_preqa_` 前缀（`local_preqa_identity.json`、`local_preqa_report.json`、`local_preqa_report.md`、`local_preqa_repair_brief.md`、`local_preqa_gate_receipt.json`），且标记 `"is_official_platform_report": false`。

---

## 核心架构铁律（v4.6.2 双轨解耦 · 对齐 `0.5.6-current.2` + `rev 819`）

1. **双轨分离裁决（杜绝标准混判与注意力噪音）**：
   - **轨道一 · `static_056`**：严格对齐官方 `0.5.6-current.2` `L0` + 3 项项目必需（`G01 / G03 / B-C03·B-C04`），按严重度一致输出 `PASS | WARN | FAIL`（有 `P0` 判 `FAIL`，仅 `P1` 判 `WARN`，仅 `P2`/0 项判 `PASS`）；
   - **轨道二 · `rollout_rev689`**：严格对齐《返修指引 rev 819》、原生 Harbor `TaskConfig` 与《ICM 兼容性说明》的内场构建/沙箱运行兼容检查（`[task].name` `<org>/<name>`、H20 禁新挂 `/proc`、两步 `unshare`、共享内核 `RLIMIT_NPROC + 通用 UID + BLAS 单线程` `EAGAIN`、Landlock `ENOSYS`、`CUDA != 12.2`、`gpus=0` 锁核、题面 `3σ`、多键 `reward.json`、`B-P02`、BuildKit secret、Compose 等），独立报告、不污染 `static_056` 主判。
   > 注：轨道内部代号沿用 `rollout_rev689`（历史简称，代码中 `gate_rollout_rev689.py` 与 `ROLLOUT_REV727_SPECS` 亦同），其**现行规范版本为 rev 819**。
2. **官方底座内层实态对接（L0）**：零篡改内嵌并调起官方 `vendor/official/unified_qa_v0.5.0/scripts/audit_current.py --prepare-only`、`audit_format_repair.inventory`（真实透传 `scan_issues` 与 `l0_facts`）及 `package_precheck_v1.2.1/check_package.py`（自动过滤已废止的旧 `3.10` 字段并重新统计 `precheck_active_counts`）。
3. **五大通用确定性外置硬闸门（L1，零题型硬编码）**：
   - `G1_056_delta`：正式脚本双写 reward 禁令、同目录双 reward 检查（`1e-4` 浮点容差并区分显式归档目录）、历史豁免声明预警、`QA21` `provenance.json`、**`0.5.6-current.2` `gpu_types` 与正式 B/R `result.json` 实际运行 GPU 对齐检查**、`B-P15` requirements/constraints 冲突与未钉版 (`==`) 检查、**`B-P07` 离线 `--find-links` wheelhouse 缺失钉版包检查**、浮动在线 `apt` 与稀疏直接依赖缺传递锁预警、`B-P14` 离线 `debs/Packages` 对账、`B-C03`/`B-C04` 官方包源与 `bnpm`、Git LFS 空壳指针、数据资产占位符无实体预警、明文密钥扫描；
   - `G2_contract_surface`：解析 `.dockerignore` + `Dockerfile` 候选可见面 `V_public`、`tests/` AST 拒绝分支与容量常量提取、文件名 vs 目录名守卫扩圈、字符 vs 字节口径缝、**5 维资源含磁盘容量声明检查（`QA15`）**、并输出 **`l2_audit_targets`** 四模块必查路径索引；
   - `G3_fault_attribution`：`.sh` CRLF 检测、**Python 完整词法作用域（含 `for/if/with/try` 块）嵌套 `def` 晚绑定检测**、**`Popen(PIPE)` 阻塞序（`.wait()` / `while .poll()` 早于 `.communicate()`）死锁检测并识别并发排空**、**`mkdtemp(0700)` + 降权子进程未开放父目录遍历权限检测**、可信故障写 `0.0` / 非数值 error 哨兵 / 混用 `-1` 与 `-10`、`tests/test.sh` 启动前清理旧 reward 检查；
   - `G4_rollout_rev689`：明确分轨 `static_056`（`B-C01` 唯一 `task.toml`、`G03` Reference `[0.15, 0.80]`、`>50 GiB`）与 `rollout_rev689`（**原生 Harbor `[task].name` 必填与 `<org>/<name>` 校验**、`B-C02` 禁 `docker_image`、禁 `snapshot.ubuntu.com`、禁非 `amd64`、禁 DinD、Landlock `ENOSYS`、**H20 沙箱拒挂新 `/proc`（`unshare --mount-proc` / `bwrap --proc /proc` / `mount -t proc`）与两步 `unshare(CLONE_NEWUSER)` -> `uid_map` -> `unshare(CLONE_NEWNS)`**、**共享内核 `RLIMIT_NPROC` + 通用 UID + BLAS 线程 `EAGAIN (errno=11)`**、`CUDA != 12.2`、Compose、BuildKit secret、非 `/workspace` 写入、`gpus=0` 锁核、长 `sleep`、题面 `3σ`）；
   - `G5_replica_sync`：Oracle 入口禁引用 `/tests/` 或 `hidden_*`、`solve.sh` CLI `--flag` 与 `solution/*.py` `argparse` 对齐、跨文件产物路径同步、**`0.5.6-current.2` 训练循环边界 `eval()`/RNG 顺序与校准 `train.log`/`reference` 同协议等价检查**。
4. **L2 四模块闭环对抗精审 + 反证防幻觉**：
   - 严格映射官方 `engineering-review` + `delivery-contract-review` 四大通用模块：**M1 `score_paths` 四结果路径**、**M2 `task_contract + public_dev + timeout_budget`**、**M3 `dependency_lock + resource_alignment + data_assets`**、**M4 `oracle + reference_calibration + delivery_lineage`（含 `expert_evidence/best_method/`）**；
   - 强制反证纪律：凡报「题面未披露 X」必须先 `grep` 核实原文 0 命中；推荐使用主力强模型，或通过工作流 `split_l2_modules=True` 四模块分治并审消除注意力稀释。

---

## 标准执行路径

### 场景 A：单题包提交前深度自检与本地预检 `.zip` 报告生成（强制底稿验卷闭环）

**严禁模型仅凭自由文本输出“没问题”放行题包！必须走完以下「出卷 -> 填卷 -> 验卷打包」三步硬闭环：**

1. **Step 1 · 生成空白考卷、L1 双轨扫描观察与返修波及半径清单（`prepare`）**：
   ```bash
   PYTHONDONTWRITEBYTECODE=1 python3 -B "<QA_SKILL_DIR>/scripts/local_preqa_pack.py" prepare \
     /path/to/candidate_dir_or_zip \
     --prev-bundle /path/to/prev_submitted.zip \
     --out-dir /tmp/preqa_work
   ```
   *(首次新包可省略 `--prev-bundle`；返修包必须传入 `--prev-bundle` 以自动提取被替换字面量的全包残留波及项 `blast_radius_ledger`！)*

2. **Step 2 · 模型逐项阅读并填满 `preqa_worksheet.json`（禁止漏项或泛化“通过”）**：
   - 先阅读 `references/adversarial-prompts.md` 与 `/tmp/preqa_work/preqa_observations.json`；
   - 完整阅读 `key_files_coverage.files` 列出的全部核心代码、配置与说明文档，登记真实 `read_ranges: [[1, lines]]` 并将 `content_read_complete` 置为 `true`；
   - 逐组填满 **6 大工程组**（含 `score_paths` 四分支）、**6 大交付合同组**（含 20 个子项与协议字段）、**6 项 `0.5.6-current.2` 增量点**（`C056-GPU` / `C056-EVAL-RNG` / `C056-LINEAGE` / `C056-FINGERPRINT` / `C056-DEV-PARITY` / `C056-SCOPE-DISCLOSURE`）、**6 项 `rev 819` 动态终检防线**及 **41 项核心检查点（`G/H/QA/T/F/CS`）**——哪怕判定为 `pass`，也必须写出针对本题的具体核验事实与精确到 `path:start-end` 的真实证据引用；
   - 对 `blast_radius_ledger.items` 中的每一处旧字面量残留命中逐行核实：若在修改模式下属漏改，先回去修代码并重跑 `prepare`；若在只读冷启动审计模式下坐实漏改，填 `confirmed_defect`（保持 `inspection_complete: true` 并自动阻断 `upload_ready`）；若属历史原件留档或合理保留，填 `historical_frozen` / `intentional_active` 与具体依据。
   - **登记填卷模型与强审（`v4.6.2`）**：把本次填卷的模型名写入 `worksheet.filler_model`；若预检出现 `static_056 / task_contract` 的契约披露类 `P1`，必须另起一个**更强模型**做第二轮独立审阅，把其模型名写入 `worksheet.strong_review.reviewer`，并将它复核过的项索引按顺序写入 `reviewed_findings`（`[0, 1, ...]`，覆盖全部此类项）。同一模型自审不计。

3. **Step 3 · 可信程序验卷并编译 `<task>_local_preqa_<ver>_<ts>.zip` 报告包（`finalize`）**：
   ```bash
   PYTHONDONTWRITEBYTECODE=1 python3 -B "<QA_SKILL_DIR>/scripts/local_preqa_pack.py" finalize \
     /path/to/candidate_dir_or_zip \
     --worksheet /tmp/preqa_work/preqa_worksheet.json \
     --out-dir ./reports/_local_preqa
   ```
   - 验卷器对任何 `unreviewed` 漏项、泛化敷衍摘要、越界或不存在的 `path:line` 引用、`blast_radius` 未决项及 L1 `P0` 硬阻断项执行**零容忍拦截**；
   - **软状态不可降级硬违规**：finding 的阻断权重由规则而非模型自述决定——显式 `blocking: true` 不会被 `status: advisory` 降为 `P1`；`not_applicable` 必须给出引用包内事实的具体理由且不得附带 findings；`blocking: false` 的 finding 以 `WARN` 级 advisory 保留，不会从报告中消失；
   - **`v4.6.2` 披露源规则（Disclosure-Source Rule，`P0` 阻断，程序化不可绕过）**：官方 `QA11·task_contract` 只认 **`instruction.md` 的明文复述**；`V_public`（`environment/public_eval/`、`environment/starter/` 等候选可见代码）**绝不作为「已披露」的替代依据**。`finalize` 会自动扫描 `contract_surface.json` 中 `scope == "unconditional"` 的**聚合型**拒收分支（跨成员等视图数、成员数上限、检查点总大小），若 `instruction.md` 在同一段（±160 字符窗口）内没有对应的结构名词 + 量化口径，直接产 `P0` 阻断；同时 AST 比对公开 Dev `evaluate*.py` 与正式 `tests/*.py` 的配置透传，公开侧窄于正式侧也直接 `P0` 阻断。实测锚点：0823-v56 `submission_contract.py:689` 等视图数、2001-v65 `starter/evaluate.py:87-91` `seq_len` 透传；
   - **`v4.6.2` 强审门（Strong-Review Gate）**：当预检出现 `static_056 / task_contract` 的**契约披露类** `P1`，`upload_ready` 必须等待 `worksheet.strong_review` 登记**第二位更强模型**的 `reviewer`（不得与 `filler_model` 相同）与逐项 `reviewed_findings`；未登记则保持 `false`，凭条写明 `strong_review_gate: blocked` 及原因。弱模型填卷必须把此类项交给强模型复核，不能自行降级放行；
   - 仅当 `upload_ready == true`（`inspection_complete == true`、双轨 `blocking == 0`、且强审门已满足）时，产出的 `<task>_local_preqa_<ver>_<ts>.zip` 内的 `local_preqa_gate_receipt.json` 才可解锁下游 `publish_submission.py --user-authorized` 上传！

---

### 场景 B：多题包并行质检编排（Workflows）

- **在 Antigravity 中（原生多智能体工作流）**：
  ```python
  run_workflow(
      ScriptPath="<QA_SKILL_DIR>/workflows/multi_pkg_qa_workflow.py",
      Description="多题包 L0+L1 双轨并发扫描与 L2 四模块分域对抗精审",
      Args={
          "packages": ["/abs/path/pkg1.zip", "/abs/path/pkg2.zip"],
          "skill_dir": "<QA_SKILL_DIR>",
          "skip_l2": False,
          "split_l2_modules": True,  # 默认按 M1-M4 四模块分治并审，消除单上下文注意力稀释
      },
  )
  ```
- **在 ZCode / CLI 终端中**：
  - 使用确定性工作流 `workflows/multi_pkg_qa.dwf.ts`，或批处理命令：
    ```bash
    python3 "<QA_SKILL_DIR>/workflows/qa_loopctl.py" batch /path/to/*.zip --out-dir ./reports/_batch_qa --jobs 4
    ```

---

## 权威参考索引
- `references/adversarial-prompts.md`：L2 四模块闭环对抗审查协议、反幻觉纪律与双轨输出 Schema
- `references/policy-056-and-rev689.md`：静态 `0.5.6-current.2` +《返修指引 rev 819》红线与双轨避坑指南
- `references/field-pitfalls-catalog.md`：真实质检报告提炼的通用高频缺陷字典
