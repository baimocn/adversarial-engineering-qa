#!/usr/bin/env python3
"""Gate 5 (Multi-Replica Fact Synchronization Gate):
Detects single-point repair drift ("fixed A, forgot B") across:
- `workspace/harbor_task/task.toml`
- `workspace/harbor_task/instruction.md`
- `workspace/harbor_task/tests/*`
- `workspace/harbor_task/solution/solve.sh`
- `paper_reproduction/supplement/*`
"""
from __future__ import annotations

from pathlib import Path
import re

from common import GateFinding, TaskBundle


def _extract_workspace_paths(text: str) -> set[str]:
    return set(re.findall(r"/workspace/[A-Za-z0-9_./-]+", text))


def run_gate_replica_sync(bundle: TaskBundle) -> list[GateFinding]:
    findings: list[GateFinding] = []

    inst_path = bundle.task_root / "instruction.md"
    solve_sh = bundle.task_root / "solution" / "solve.sh"
    tests_dir = bundle.task_root / "tests"

    inst_txt = bundle.read_text_safe(inst_path) or ""
    solve_txt = bundle.read_text_safe(solve_sh) or ""
    tests_txt_parts: list[str] = []
    if tests_dir.is_dir():
        for tf in sorted(tests_dir.rglob("*")):
            t = bundle.read_text_safe(tf)
            if t:
                tests_txt_parts.append(t)
    tests_txt = "\n".join(tests_txt_parts)

    # 1. Check Oracle mandatory entry `solution/solve.sh`
    if not solve_sh.is_file():
        findings.append(
            GateFinding(
                gate="G5_replica_sync",
                check_id="H02",
                rule="oracle",
                severity="P0",
                title="缺失强制要求的 Oracle 标准入口 solution/solve.sh",
                reason=f"在 `{bundle.rel_task_root}/solution/solve.sh` 未找到标准入口脚本。",
                remediation="提供可执行的 workspace/harbor_task/solution/solve.sh 作为唯一标准 Oracle 入口。",
                evidence=[bundle.rel_task_root],
            )
        )

    # 2. Cross-check `/workspace/solution/...` submission output paths declared in instruction.md vs consumed in tests/
    if inst_txt and tests_txt:
        inst_paths = {p.rstrip(".,;:`'\")") for p in _extract_workspace_paths(inst_txt)}
        # Only check candidate submission output artifacts (under /workspace/solution or /workspace/submissions),
        # not public dev / starter helper paths like /workspace/public_eval/...
        inst_submission_files = {
            p
            for p in inst_paths
            if (p.startswith("/workspace/solution/") or p.startswith("/workspace/output/"))
            and Path(p).suffix in {".py", ".json", ".csv", ".pt", ".pth", ".npz", ".npy", ".parquet", ".txt", ".yaml", ".so", ".cu"}
        }
        for ap in sorted(inst_submission_files):
            fname = Path(ap).name
            parent = str(Path(ap).parent)
            if ap not in tests_txt and fname not in tests_txt and parent not in tests_txt:
                findings.append(
                    GateFinding(
                        gate="G5_replica_sync",
                        check_id="QA11",
                        rule="artifact_binding",
                        severity="P1",
                        title=f"instruction.md 提及的候选提交产物 `{ap}` 在 tests/ 中未检出对应读取线索",
                        reason=(
                            f"instruction.md 引用了候选输出路径 `{ap}`，但在 tests/ 全部评测脚本中既未发现该完整路径也未发现文件名 `{fname}`；"
                            "请核查是否因上轮返修改名导致题面与评测器路径副本失步。"
                        ),
                        remediation="对齐 instruction.md、solution/solve.sh 与 tests/ 中的候选产物路径声明。",
                        evidence=[f"{bundle.rel(inst_path)}:1"],
                    )
                )

    # 3. Cross-check task.toml `artifacts` transfer paths vs tests/ reads
    cfg = bundle.task_config
    declared_artifacts: list[str] = []
    for sec_key in ("environment", "agent", "verifier", "artifacts"):
        sec = cfg.get(sec_key)
        if isinstance(sec, list):
            declared_artifacts.extend(str(x) for x in sec)
        elif isinstance(sec, dict):
            arts = sec.get("artifacts")
            if isinstance(arts, list):
                declared_artifacts.extend(str(x) for x in arts)
    if declared_artifacts and solve_txt:
        # Verify solve.sh touches or references at least one declared artifact prefix or /workspace
        matched = any(
            (art.split(":")[0].strip() in solve_txt) or ("/workspace" in solve_txt)
            for art in declared_artifacts
        )
        if not matched:
            findings.append(
                GateFinding(
                    gate="G5_replica_sync",
                    check_id="F04",
                    rule="artifact_binding",
                    severity="P1",
                    title="task.toml 声明的 artifacts 移交路径与 solution/solve.sh 输出无交集",
                    reason=f"task.toml 声明移交 {declared_artifacts}，但 solution/solve.sh 中未发现匹配的落盘目录线索。",
                    remediation="核对 Separate Verifier 阶段从 Agent 容器移交到 Verifier 容器的 artifacts 路径是否覆盖 solve.sh 真实产物位置。",
                    evidence=[f"{bundle.rel(solve_sh)}:1"],
                )
            )

    return findings
