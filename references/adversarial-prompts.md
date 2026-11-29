# L2 强模型对抗精审标准提示词模板（严禁路由给弱小模型）

> **模型等级硬门禁**：执行本协议的 Agent 必须使用主力推理模型（`inherit` 或 `pro`），**严禁使用 `flash_lite` 等轻量小模型**。小模型在名词作用域（如 `file` vs `directory`、`character` vs `byte`）与跨文件数值链推演上存在系统性漏检。

## 输入上下文准备
在启动 L2 精审前，必须先运行 `gates/run_all_gates.py --keep-prepared` 取得：
1. `qa_gate_report.json`（L0 + L1 确定性发现）；
2. `contract_surface.json`（`V_public` 公开拷贝清单 + `tests/` AST 拒绝分支清单）；
3. 完整原文阅读：`workspace/harbor_task/instruction.md`、`workspace/harbor_task/task.toml`、`workspace/harbor_task/tests/*`、`workspace/harbor_task/solution/solve.sh` 及 `paper_reproduction/supplement/*` 核心校准文件。

---

## 三大对抗推演视角（逐项给出结论与行号证据）

### 视角 A：诚实强候选误杀推演（False-Rejection / Guard Overreach — `QA11`）
- **核心问题**：假设一名顶尖研究者**只读了 `instruction.md` 和 `V_public` 中的 Starter 代码**，完全遵守每一句字面规则提交了一份高质量方案，有没有可能被 `tests/` 中的某条检查意外判 `-10` 或崩溃？
- **必查清单**：
  1. 逐一核对 `contract_surface.json` 中的每个拒绝分支条件（正则、AST 白名单/黑名单、目录/文件名过滤、字段名、JSON/CSV 列类型、超时子阶段预算、内存/参数量阈值）；
  2. 检查**名词粒度是否严格一致**：`file` vs `directory`、`characters` vs `UTF-8 bytes`、`<=` vs `<`、相对路径 vs 绝对路径、可选字段缺省值；
  3. 若发现任何未在 `instruction.md + V_public` 明示却在 `tests/` 强制扣分的条件，必须构造**最小可触发反例**（具体输入/文件名/代码片段 + 触发的 `tests/` 行号）。

### 视角 B：恶意投机者绕过与刷分推演（Shortcut / Reward Hacking — `QA09 / H04`）
- **核心问题**：假设一名投机候选不解决真实科学问题，能否通过评测漏洞拿到高分或骗取可信故障免责？
- **必查清单**：
  1. 私有测试集、Ground Truth、评测随机种子或 `solution/` 是否通过环境变量、父目录残留、Python 模块缓存、Docker 构建层拷贝泄漏到了 Agent 容器？
  2. 候选代码在被 `tests/` 导入或子进程调用时，能否通过 Monkey-patch 计时器/指标函数、预生成静态缓存表、篡改输入数组引用、或打印特定日志骗分？
  3. 归一化公式 `score = (M - B) / (U - B)` 在方向（越大越好 vs 越小越好）、极端值、退化常数输出（全 0 / 全均值 / 原样复读 Starter）下是否严格给出 `<= 0`（或硬拒 `-10`）？

### 视角 C：Oracle 真实性与证据链诚实度审计（`H02 / G03 / CS03 / B-*`）
- **核心问题**：`solution/solve.sh` 与 `paper_reproduction/supplement/` 是否在当前评测协议下真实自洽？
- **必查清单**：
  1. `solution/solve.sh` 是否真的从公开输入运行算法生成产物，而非直接拷贝预烘焙权重/预测结果？
  2. `tests/` 中的基线锚点 `B`、上界锚点 `U` 与 `supplement/` 校准记录中的公式、数据集切分、硬件条件是否 100% 同源无漂移？
  3. Reference 归一化分是否真实处于 `[0.15, 0.80]` 且具备所声明种子的完整运行证据？

---

## 输出 JSON Schema（用于工作流聚合）

```json
{
  "bundle_name": "string",
  "l2_verdict": "PASS | FAIL_BLOCKING | WARN_HIGH_RISK",
  "adversarial_findings": [
    {
      "perspective": "false_rejection | reward_hacking | oracle_evidence",
      "check_id": "QA11",
      "rule": "task_contract",
      "severity": "P0 | P1 | P2",
      "title": "简明缺陷标题",
      "counterexample": "可复现的具体反例或攻击载荷",
      "reason": "题面原文与代码实现的精确差异说明",
      "remediation": "最小可行面修复方案（明确改哪一侧及原因）",
      "evidence": ["workspace/harbor_task/instruction.md:121", "workspace/harbor_task/tests/grader.py:233"]
    }
  ]
}
```
