---
name: adversarial-engineering-qa
description: 面向未提交 AutoResearch/Harbor 题包的交付前深度质检与多包编排 Skill（v4.3 双轨防过拟合版）。以官方质检底座为 L0，外置五大通用确定性硬闸门（严格拆分 0.5.6 静态验收与 rev 689 内场构建终检双轨），并内嵌官方工程六组+合同六组映射的 L2 四模块闭环对抗审查、单包自愈 Loop 与多题包分域并行 Workflows。
---

# AutoResearch 交付前深度质检与多题包编排（v4.3）

本 Skill 专用于**题包尚未提交至平台前的本地攻防自检**（已提交题包的飞书盯盘告警与四步返修重传请协同使用 `autoresearch-loop` 返修 Skill）。

> **路径约定**：下文中的 `<QA_SKILL_DIR>` 指**当前这份 `SKILL.md` 所在的绝对目录**（通常为 `<workspace>/.agents/skills/adversarial-engineering-qa` 或 `~/.agents/skills/adversarial-engineering-qa`）。执行终端命令时请直接代入该真实路径，切勿在交互 Shell 中使用 `${BASH_SOURCE[0]}`。

---

## 核心架构铁律（v4.3 双轨解耦）

1. **双轨分离裁决（杜绝标准混判与注意力噪音）**：
   - **轨道一 · `static_056`**：严格对齐官方 `0.5.6-current.1` `L0` + 3 项项目必需（`G01 / G03 / B-C03·B-C04`），按严重度一致输出 `PASS | WARN | FAIL`（有 `P0` 判 `FAIL`，仅 `P1` 判 `WARN`，仅 `P2`/0 项判 `PASS`）；
   - **轨道二 · `rollout_rev689`**：严格对齐《返修指引 rev 689》与《ICM 兼容性说明》的内场构建/Linux 5.4 运行兼容预警（`CUDA != 12.2`、`gpus=0` 锁核、题面 `3σ`、多键 `reward.json`、`B-P02`、BuildKit secret、Compose 等），独立报告、不污染 `static_056` 主判。
2. **官方底座内层实态对接（L0）**：零篡改内嵌并调起官方 `vendor/official/unified_qa_v0.5.0/scripts/audit_current.py --prepare-only`、`audit_format_repair.inventory`（真实透传 `scan_issues` 与 `l0_facts`）及 `package_precheck_v1.2.1/check_package.py`（自动过滤已废止的旧 `3.10` 字段并重新统计 `precheck_active_counts`）。
3. **五大通用确定性外置硬闸门（L1，零题型硬编码）**：
   - `G1_056_delta`：正式脚本双写 reward 禁令、同目录双 reward 检查（`1e-4` 浮点容差并区分显式归档目录）、历史豁免声明预警、`QA21` `provenance.json`、`B-P15` requirements/constraints 冲突与未钉版 (`==`) 检查、浮动在线 `apt` 与稀疏直接依赖缺传递锁预警、`B-P14` 离线 `debs/Packages` 对账、`B-C03`/`B-C04` 官方包源与 `bnpm`、Git LFS 空壳指针、数据资产占位符无实体预警、明文密钥扫描；
   - `G2_contract_surface`：解析 `.dockerignore` + `Dockerfile` 候选可见面 `V_public`、`tests/` AST 拒绝分支与容量常量提取、文件名 vs 目录名守卫扩圈、字符 vs 字节口径缝、**5 维资源含磁盘容量声明检查（`QA15`）**、并输出 **`l2_audit_targets`** 四模块必查路径索引；
   - `G3_fault_attribution`：`.sh` CRLF 检测、**Python 完整词法作用域（含 `for/if/with/try` 块）嵌套 `def` 晚绑定检测**、**`Popen(PIPE)` 阻塞序（`.wait()` / `while .poll()` 早于 `.communicate()`）死锁检测并识别并发排空**、**`mkdtemp(0700)` + 降权子进程未开放父目录遍历权限检测**、可信故障写 `0.0` / 非数值 error 哨兵 / 混用 `-1` 与 `-10`、`tests/test.sh` 启动前清理旧 reward 检查；
   - `G4_rollout_rev689`：明确分轨 `static_056`（`B-C01` 唯一 `task.toml`、`G03` Reference `[0.15, 0.80]`、`>50 GiB`）与 `rollout_rev689`（`B-C02` 禁 `docker_image`、禁 `snapshot.ubuntu.com`、禁非 `amd64`、禁 DinD、Linux 5.4 Landlock/`unshare`、`CUDA != 12.2`、Compose、BuildKit secret、非 `/workspace` 写入、`gpus=0` 锁核、长 `sleep`、题面 `3σ`）；
   - `G5_replica_sync`：Oracle 入口禁引用 `/tests/` 或 `hidden_*`、`solve.sh` CLI `--flag` 与 `solution/*.py` `argparse` 对齐、跨文件产物路径同步。
4. **L2 四模块闭环对抗精审 + 反证防幻觉**：
   - 严格映射官方 `engineering-review` + `delivery-contract-review` 四大通用模块：**M1 `score_paths` 四结果路径**、**M2 `task_contract + public_dev + timeout_budget`**、**M3 `dependency_lock + resource_alignment + data_assets`**、**M4 `oracle + reference_calibration + delivery_lineage`（含 `expert_evidence/best_method/`）**；
   - 强制反证纪律：凡报「题面未披露 X」必须先 `grep` 核实原文 0 命中；推荐使用主力强模型，或通过工作流 `split_l2_modules=True` 四模块分治并审消除注意力稀释。

---

## 标准执行路径

### 场景 A：单题包提交前深度自检（或自检-修复收敛 Loop）

1. **初始化收敛状态机并跑第一轮 L0+L1 双轨硬闸门**：
   ```bash
   python3 "<QA_SKILL_DIR>/workflows/qa_loopctl.py" loop-init /path/to/task.zip --state-dir /tmp/qa_loop_task
   python3 "<QA_SKILL_DIR>/workflows/qa_loopctl.py" loop-step --state-dir /tmp/qa_loop_task --keep-prepared
   ```
   *(一次性单包扫描：`python3 "<QA_SKILL_DIR>/gates/run_all_gates.py" /path/to/task.zip --out-dir /tmp/qa_out --keep-prepared`)*

2. **执行 L2 四模块闭环精审**：
   - 先阅读 `references/adversarial-prompts.md` 与 `references/policy-056-and-rev689.md`；
   - 优先阅读 `qa_gate_report.json` 中的 `static_056_findings` 与 `contract_surface.json` 中的 `l2_audit_targets`，逐模块审完 M1–M4（覆盖 `tests/`、`public_eval/`、`Dockerfile/requirements*`、`solution/` 与 `expert_evidence/best_method/`）；
   - 输出双轨裁决（`static_056_decision` + `rollout_rev689_decision`）及每条隐患的精确 `文件路径:行号`、反例与最小可行面修复方案。

3. **循环收敛（Loop）**：
   - 修复重打包后调用：
     ```bash
     python3 "<QA_SKILL_DIR>/workflows/qa_loopctl.py" loop-step --state-dir /tmp/qa_loop_task --target /path/to/task_fixed.zip
     ```
   - 满足 `static_056 P0 == 0`、`new_regression_count == 0` 且 L2 `static_056_decision == PASS` 后放行提交。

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
- `references/policy-056-and-rev689.md`：静态 `0.5.6-current.1` +《返修指引 rev 689》红线与双轨避坑指南
- `references/field-pitfalls-catalog.md`：真实质检报告提炼的通用高频缺陷字典
