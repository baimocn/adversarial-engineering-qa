---
name: adversarial-engineering-qa
description: 面向未提交 AutoResearch/Harbor 题包的交付前深度质检与多包编排 Skill（v4.1 生产加固版）。以平台官方质检脚本为内层底座，外置 0.5.6 增量与依赖闭合、契约表面与容量上限差分、故障归因与静态运行安全（CRLF/嵌套def/管道死锁）、《返修指引 rev 689》16 条构建与 Linux 5.4 终检、多副本与 Oracle 对齐五大确定性硬闸门，并内嵌单包自愈 Loop 与多题包并行 Workflows（强制使用主力强模型执行语义对抗，严禁小模型敷衍）。
---

# AutoResearch 交付前深度质检与多题包编排（v4.1）

本 Skill 专用于**题包尚未提交至平台前的本地攻防自检**（已提交题包的飞书盯盘告警与四步返修重传请协同使用 `autoresearch-loop` 返修 Skill）。

> **路径约定**：下文中的 `<QA_SKILL_DIR>` 指**当前这份 `SKILL.md` 所在的绝对目录**（通常为 `<workspace>/.agents/skills/adversarial-engineering-qa` 或 `~/.agents/skills/adversarial-engineering-qa`）。执行终端命令时请直接代入该真实路径，切勿在交互 Shell 中使用 `${BASH_SOURCE[0]}`。

---

## 核心架构铁律

1. **官方底座内层零漏报（L0）**：零篡改内嵌并自动调起官方 `vendor/official/unified_qa_v0.5.0/scripts/audit_current.py`（含 `engineering_review`、`delivery_contract_review`、`harbor_review`、`docker_paths`）与 `package_precheck_v1.2.1/check_package.py`（自动过滤已被 `rev 689` 废止的旧 `3.10` 字段噪音）。
2. **五大确定性外置硬闸门（L1，严格对齐官方原文语义与 `P0` 硬阻断 / `P1` 风险预警分层）**：
   - `G1_056_delta`：全包双 reward 文件区分活跃目录（`P0`）与历史归档（`P1`）、正式脚本真实写操作双写禁令、`historical_calibration_source_gap` 预警、非 `paper_faithful` 方法 `provenance.json`（`QA21`）、`requirements*.txt` vs `constraints*.txt` 冲突（`B-P15`）、离线 `debs/Packages` 对账（`B-P14`）、`B-C03` 第三方 PPA/非官方镜像源、`B-C04` npm 强制 `bnpm.byted.org`、`B-P02` 禁止 `trusted=yes`/关签名绕过、Case 3 Git LFS 空壳指针阻断、明文密钥扫描；
   - `G2_contract_surface`：解析 `.dockerignore` + `environment/Dockerfile` 候选可见面 `V_public`、`tests/` AST 拒绝分支与 `MAX_*_BYTES` / `_MAX_CKPT_BYTES` 容量上限提取并对照题面、文件名 vs 目录名守卫扩圈、字符 vs UTF-8 字节口径缝；
   - `G3_fault_attribution`：`.sh` 脚本 Windows CRLF（`tests/`/`solution/` 为 `P0`，`starter/` 为 `P1`）、Python 嵌套 `def` 定义晚于调用、`Popen(PIPE)+wait()` 管道死锁、宽泛 `except` 误判 `-10`、可信异常分支写 `0.0`、候选可控 `stdout` 伪造免责、非有限浮点数防护；
   - `G4_rollout_rev689`：严格区分**内场 `P0` 硬阻断**（`B-C01` 唯一 `task.toml`、`B-C02` 禁 `docker_image`、禁 `snapshot.ubuntu.com`、禁非 `linux/amd64`、禁 `/var/run/docker.sock` DinD、无回退 Landlock / 裸 `unshare -m/-p/-n` / `--mount-proc`、`G03` Reference `[0.15, 0.80]`、`>50 GiB`）与 **`P1` 兼容性/评审预警**（任何 `CUDA != 12.2` 及非 `cu122` 轮子、Docker Compose 单独评审、BuildKit secret 提前申报、`snapshot.debian.org`、构建上下文单文件 `>5 GiB`、非 `/workspace` 含 `/tmp` 写入风险、`gpu_types` 缺失 `H20`、CPU 阶段锁核数内存、1h 长 `sleep`、题面 `3σ`）；
   - `G5_replica_sync`：Oracle 入口禁引用 `/tests/` 或 `hidden_*`、Oracle `solve.sh` CLI `--flag` 与 `solution/*.py` `argparse` 拼写对齐、跨 `task.toml`/`instruction.md`/`tests/`/`solution/` 多副本路径同步。
3. **主力强模型对抗精审（L2 · 严禁弱小模型）**：跨文档语义契约比对必须由主力强模型（`inherit` / `pro`，**禁止路由给 `flash_lite`**）读取 L1 生成的 `contract_surface.json` 与原文执行三视角推演（详见 `references/adversarial-prompts.md`）。

---

## 标准执行路径

### 场景 A：单题包提交前深度自检（或自检-修复收敛 Loop）

1. **初始化收敛状态机并跑第一轮 L0+L1 硬闸门**（自动保留只读解包目录供 L2 阅读）：
   ```bash
   python3 "<QA_SKILL_DIR>/workflows/qa_loopctl.py" loop-init /path/to/task.zip --state-dir /tmp/qa_loop_task
   python3 "<QA_SKILL_DIR>/workflows/qa_loopctl.py" loop-step --state-dir /tmp/qa_loop_task --keep-prepared
   ```
   *(若仅做一次性单包扫描：`python3 "<QA_SKILL_DIR>/gates/run_all_gates.py" /path/to/task.zip --out-dir /tmp/qa_out --keep-prepared`)*

2. **执行 L2 主力强模型三视角对抗精审**：
   - 先阅读 `references/adversarial-prompts.md` 与 `references/policy-056-and-rev689.md`；
   - 阅读上一步产出的 `qa_gate_report.json`、`contract_surface.json`（含 `capacity_constants` 与 `verifier_rejection_branches`），并在 `_work/uqa_prepare/inspection/source` 完整通读 `instruction.md`、`tests/*`、`solution/solve.sh` 与 `supplement/*`；
   - 输出所有 `P0 / P1 / P2` 隐患，每条附带 `文件路径:行号`、触发反例与最小可行面修复方案。

3. **循环收敛（Loop）**：
   - 修复重打包后调用：
     ```bash
     python3 "<QA_SKILL_DIR>/workflows/qa_loopctl.py" loop-step --state-dir /tmp/qa_loop_task --target /path/to/task_fixed.zip
     ```
   - 满足 `P0 == 0` 且 `new_regression_count == 0`（`converged: true`）后方可放行提交。

---

### 场景 B：多题包并行质检编排（Workflows）

- **在 Antigravity 中（原生多智能体工作流）**：
  直接调用 `run_workflow` 工具执行内嵌工作流脚本（代入当前 `<QA_SKILL_DIR>` 绝对路径）：
  ```python
  run_workflow(
      ScriptPath="<QA_SKILL_DIR>/workflows/multi_pkg_qa_workflow.py",
      Description="多题包 L0+L1 硬闸门并发扫描与 L2 强模型对抗精审",
      Args={
          "packages": ["/abs/path/pkg1.zip", "/abs/path/pkg2.zip"],  # 留空则自动扫描 submissions/ 下各题最新包
          "skill_dir": "<QA_SKILL_DIR>",
          "skip_l2": False,
      },
  )
  ```
- **在 ZCode / CLI 终端中**：
  - 使用确定性工作流 `workflows/multi_pkg_qa.dwf.ts`，或直接通过 CLI 并发跑批处理看板：
    ```bash
    python3 "<QA_SKILL_DIR>/workflows/qa_loopctl.py" batch /path/to/*.zip --out-dir ./reports/_batch_qa --jobs 4
    ```

---

## 权威参考索引
- `references/policy-056-and-rev689.md`：静态 `0.5.6-current.1` +《返修指引 rev 689》16 条红线与双标避坑指南
- `references/adversarial-prompts.md`：L2 主力强模型三视角对抗推演标准协议与输出 Schema
- `references/field-pitfalls-catalog.md`：38+ 份真实质检报告提炼的十大高频死法字典
