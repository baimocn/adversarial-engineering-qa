# adversarial-engineering-qa (v4.0 Clean-Slate Edition)

面向未提交 AutoResearch / Harbor 论文评测题包的**交付前深度质检与多包编排 Skill**（基于飞书平台 `0.5.6-current.1` 静态标准、《返修指引 rev 689》16 条红线、官方原装质检脚本与 38+ 份真实平台质检报告从零构建）。

> 旧版 `v2.x ~ v3.3` 代码已完整归档至 `legacy/v3-archive` 分支。

## 目录结构

- `SKILL.md` — Skill 主控协议（强模型路由约束 + 单包自检收敛 Loop + 多包并行 Workflows）
- `vendor/official/` — 零篡改内嵌官方三件套底座（`unified_qa_v0.5.0`、`package_precheck_v1.2.1`、`supplement_audit_v1.0.1`）
- `gates/` — 五大确定性 Python/AST 硬闸门与统一运行器 `run_all_gates.py`
- `workflows/` — Antigravity 原生 `multi_pkg_qa_workflow.py`（`run_workflow`）、跨宿主 CLI 状态机 `qa_loopctl.py` 与 ZCode `multi_pkg_qa.dwf.ts`
- `references/` — 最新政策速查表、L2 强模型三视角对抗提示词与实战踩坑字典
- `tests/` — 基于真实历史缺陷切片的回归验证套件

## 快速开始

```bash
# 单题包 L0+L1 硬闸门自检
python3 gates/run_all_gates.py /path/to/task.zip --out-dir /tmp/qa_out

# 多题包并发批处理质检看板
python3 workflows/qa_loopctl.py batch /path/to/*.zip --out-dir /tmp/qa_batch --jobs 4
```
