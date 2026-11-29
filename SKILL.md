---
name: adversarial-engineering-qa
description: 面向未提交 AutoResearch/Harbor 题包的交付前深度质检与多包编排 Skill（v4.0 从零重构版）。以平台官方质检脚本为内层底座，外置 0.5.6 增量严审、契约表面双向差分、四分支故障归因、《返修指引 rev 689》16 条构建与 Linux 5.4 终检五大确定性硬闸门，并内嵌单包自愈 Loop 与多题包并行 Workflows（强制使用主力强模型执行语义对抗，严禁小模型敷衍）。
---

# AutoResearch 交付前深度质检与多题包编排（v4.0）

本 Skill 专用于**题包尚未提交至平台前的本地攻防自检**（已提交题包的飞书盯盘告警与四步返修重传请协同使用 `autoresearch-loop` 返修 Skill）。

## 核心架构铁律

1. **官方底座内层零漏报（L0）**：零篡改内嵌并自动调起官方 `vendor/official/unified_qa_v0.5.0/scripts/audit_current.py`（含 `engineering_review`、`delivery_contract_review`、`harbor_review`、`docker_paths`）与 `package_precheck_v1.2.1/check_package.py`（自动过滤已被 `rev 689` 废止的旧 `3.10` 字段噪音）。
2. **五大确定性外置硬闸门（L1）**：基于飞书最新政策与 38+ 份真实打回报告固化为纯 Python/AST 扫描器（`gates/run_all_gates.py`）：
   - `G1_056_delta`：全包（含历史 `expert_evidence`/`optimization_evidence`）双 reward `1e-12` 唯一性、正式脚本双写禁令、`historical_calibration_source_gap` 豁免反噬风险、非 `paper_faithful` 方法 `provenance.json` 绑定、离线 `file:` apt 源 `InRelease` 验签；
   - `G2_contract_surface`：`environment/Dockerfile` 候选可见面 `V_public` 提取、`tests/` AST 拒绝分支提取、文件名 vs 目录名守卫扩圈（如 `os.walk` 误拦 `dirs`）、字符 vs UTF-8 字节口径缝；
   - `G3_fault_attribution`：宽泛 `except Exception` 误判 `-10`、候选可控 `stdout` 伪造 `infra` 免责、非有限浮点数 `NaN/Inf` 与 `test.sh` 错误传播；
   - `G4_rollout_rev689`：《返修指引 rev 689》全部 16 条红线（全包唯一 `task.toml`、禁 `docker_image`/Compose/BuildKit secret/`snapshot.ubuntu.com`、构建期禁探测 GPU、`Linux 5.4` 内核禁无回退 Landlock 与 `unshare --mount-proc`、CUDA `<= 12.2`、CPU 题 `gpus=0` 不锁核数内存、>=60s 固定 `sleep` 超时风险、题面迁出作者侧 `3σ` 要求、Reference 分落在 `[0.15, 0.80]`、单文件 `<= 5 GiB`）；
   - `G5_replica_sync`：跨 `task.toml`、`instruction.md`、`tests/`、`solution/solve.sh` 多副本路径与移交契约一致性。
3. **主力强模型对抗精审（L2 · 严禁弱小模型）**：所有跨文档语义契约比对必须由主力强模型（`inherit` / `pro`，**禁止路由给 `flash_lite`**）读取 L1 生成的 `contract_surface.json` 与原文执行三视角推演（详见 `references/adversarial-prompts.md`）。

---

## 标准执行路径

### 场景 A：单题包提交前深度自检（或自检-修复收敛 Loop）

1. **初始化收敛状态机并跑第一轮 L0+L1 硬闸门**（自动保留只读解包目录供 L2 阅读）：
   ```bash
   SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
   python3 "$SKILL_DIR/workflows/qa_loopctl.py" loop-init /path/to/task.zip --state-dir /tmp/qa_loop_task
   python3 "$SKILL_DIR/workflows/qa_loopctl.py" loop-step --state-dir /tmp/qa_loop_task --keep-prepared
   ```
   *(若仅做一次性单包扫描，直接运行：`python3 "$SKILL_DIR/gates/run_all_gates.py" /path/to/task.zip --out-dir /tmp/qa_out --keep-prepared`)*

2. **执行 L2 主力强模型三视角对抗精审**：
   - 先阅读 `references/adversarial-prompts.md` 与 `references/policy-056-and-rev689.md`；
   - 阅读上一步产出的 `qa_gate_report.json`、`contract_surface.json`，并在 `_work/uqa_prepare/inspection/source` 中完整通读 `instruction.md`、`tests/*`、`solution/solve.sh` 与 `supplement/*`；
   - 输出所有 `P0`（必死阻断）、`P1`（高危打回风险）、`P2`（工程加固建议），每条必须附带 `文件路径:行号`、触发反例与最小可行面修复方案。

3. **循环收敛（Loop）**：
   - 若检出 `P0/P1` 隐患并在本地完成修复重打包，调用：
     ```bash
     python3 "$SKILL_DIR/workflows/qa_loopctl.py" loop-step --state-dir /tmp/qa_loop_task --target /path/to/task_fixed.zip
     ```
   - 状态机自动对比上一轮结果，校验 `P0 == 0` 且 `new_regression_count == 0` 后判定 `converged: true` 方可放行提交。

---

### 场景 B：多题包并行质检编排（Workflows）

- **在 Antigravity 中（推荐原生多智能体工作流）**：
  直接调用 `run_workflow` 工具执行内嵌工作流脚本：
  ```python
  run_workflow(
      ScriptPath="/home/baimo/projects/_refs/adversarial-engineering-qa/workflows/multi_pkg_qa_workflow.py",
      Description="多题包 L0+L1 硬闸门并发扫描与 L2 强模型对抗精审",
      Args={
          "packages": ["/abs/path/pkg1.zip", "/abs/path/pkg2.zip"],  # 留空则自动发现 submissions/ 下各题最新包
          "skip_l2": False
      }
  )
  ```
- **在 ZCode / CLI 终端中**：
  - 使用确定性工作流定义 `workflows/multi_pkg_qa.dwf.ts`，或直接通过 CLI 并发跑批处理硬闸门看板：
    ```bash
    python3 "$SKILL_DIR/workflows/qa_loopctl.py" batch /path/to/*.zip --out-dir ./reports/_batch_qa --jobs 4
    ```

---

## 权威参考索引
- `references/policy-056-and-rev689.md`：静态 `0.5.6-current.1` +《返修指引 rev 689》16 条红线速查表
- `references/adversarial-prompts.md`：L2 主力强模型三视角对抗推演标准协议与输出 Schema
- `references/field-pitfalls-catalog.md`：38+ 份真实质检报告提炼的十大高频死法字典
