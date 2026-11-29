#!/usr/bin/env python3
"""Gate 5 (Multi-Replica Fact Synchronization & Oracle Integrity Gate, v4.1):
Detects single-point repair drift ("fixed A, forgot B") & Oracle runtime breakage across:
- `workspace/harbor_task/task.toml`
- `workspace/harbor_task/instruction.md`
- `workspace/harbor_task/tests/*`
- `workspace/harbor_task/solution/solve.sh` & `solution/*.py`
- `paper_reproduction/supplement/*`

Added in v4.1 (from 19 real Oracle rejections in field corpus):
- Detects `solution/solve.sh` hardcoding Verifier-only `/tests/` or `hidden_assets` paths (0340 round1);
- Detects CLI `--flag` mismatch between `solution/solve.sh` and invoked `solution/*.py` `argparse` flags (0823-v50).
"""
from __future__ import annotations

import ast
from pathlib import Path
import re

from common import GateFinding, TaskBundle, find_regex_lines


def _extract_workspace_paths(text: str) -> set[str]:
    return set(re.findall(r"/workspace/[A-Za-z0-9_./-]+", text))


def _extract_argparse_flags(py_text: str) -> tuple[set[str], bool]:
    """Extract all `--long-flag` names from `add_argument(...)` calls and detect `parse_known_args`."""
    flags: set[str] = set()
    uses_known = "parse_known_args" in py_text
    try:
        tree = ast.parse(py_text)
    except SyntaxError:
        return flags, uses_known
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "add_argument":
            for arg in node.args:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value.startswith("--"):
                    flags.add(arg.value)
    return flags, uses_known


def _check_oracle_cli_flags(bundle: TaskBundle, solve_sh: Path, solve_txt: str) -> list[GateFinding]:
    """Cross-check long `--flags` passed by `solution/solve.sh` to sibling `solution/*.py` scripts."""
    findings: list[GateFinding] = []
    sol_dir = solve_sh.parent
    py_scripts = {p.name: p for p in sol_dir.rglob("*.py") if p.is_file()}
    if not py_scripts:
        return findings

    # Join shell backslash continuations
    logical = ""
    start_ln = 1
    rel_solve = bundle.rel(solve_sh)
    for ln, raw in enumerate(solve_txt.splitlines(), start=1):
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        if not logical:
            start_ln = ln
        if s.endswith("\\"):
            logical += s[:-1] + " "
            continue
        logical += s
        # Look for `python... <path/to/script.py> --flag1 ...`
        m = re.search(r"\bpython3?(?:\.\d+)?\b[^\n;|&]*?([A-Za-z0-9_./-]+\.py)\b([^\n;|&]*)", logical)
        if m:
            script_name = Path(m.group(1)).name
            tail = m.group(2)
            target_py = py_scripts.get(script_name)
            if target_py is not None:
                py_txt = bundle.read_text_safe(target_py) or ""
                defined_flags, uses_known = _extract_argparse_flags(py_txt)
                if defined_flags and not uses_known:
                    passed_flags = re.findall(r"(?<!\S)(--[a-zA-Z0-9][a-zA-Z0-9_-]*)", tail)
                    for pf in passed_flags:
                        if pf in {"--help", "--version"}:
                            continue
                        if pf not in defined_flags:
                            # Check if underscore/hyphen twin exists (classic 0823-v50 typo!)
                            alt_u = pf.replace("-", "_")
                            alt_h = "--" + pf[2:].replace("_", "-")
                            hint = ""
                            if alt_u in defined_flags or alt_h in defined_flags:
                                hint = f"（目标脚本实际定义的是 `{alt_u if alt_u in defined_flags else alt_h}`！）"
                            findings.append(
                                GateFinding(
                                    gate="G5_replica_sync",
                                    check_id="H01",
                                    rule="oracle",
                                    severity="P0",
                                    title=f"Oracle 脚本传入未定义的 CLI 参数 `{pf}`{hint}",
                                    reason=(
                                        f"{rel_solve}:{start_ln} 调用 `{script_name}` 时传入参数 `{pf}`，"
                                        f"但 `{bundle.rel(target_py)}` 的 argparse 未定义该选项{hint}，Oracle 运行时将直接报错退出。"
                                    ),
                                    remediation=f"将 {rel_solve}:{start_ln} 中的 `{pf}` 与 {bundle.rel(target_py)} 的 `add_argument` 定义严格对齐。",
                                    evidence=[f"{rel_solve}:{start_ln}", f"{bundle.rel(target_py)}:1"],
                                )
                            )
        logical = ""
    return findings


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
    elif solve_txt:
        # 1A. Check if solve.sh illegally depends on Verifier-only `/tests/` or `hidden_assets` (0340 round1!)
        rel_solve = bundle.rel(solve_sh)
        priv_hits = [
            h
            for h in find_regex_lines(solve_txt, r"/tests/|hidden_assets|hidden_expert|hidden_test")
            if not h[1].startswith("#") and not re.match(r"^(?:echo|printf|log)\b", h[1])
        ]
        if priv_hits:
            findings.append(
                GateFinding(
                    gate="G5_replica_sync",
                    check_id="H01",
                    rule="oracle",
                    severity="P0",
                    title="Oracle 入口 solution/solve.sh 引用了 Verifier 独占的 /tests/ 或 hidden 私有路径",
                    reason=(
                        f"{rel_solve}:{priv_hits[0][0]} 出现 `{priv_hits[0][1]}`；"
                        "Separate Verifier 模式下 Agent Work 容器不存在 `/tests/` 及私有测试资产，Oracle 将直接失败（同 0340 首轮打回案例）。"
                    ),
                    remediation="修改 solution/solve.sh 仅使用 Work 镜像内公开可见的数据与代码路径生成提交物。",
                    evidence=[f"{rel_solve}:{priv_hits[0][0]}"],
                )
            )
        # 1B. Check CLI flag alignment between solve.sh and solution/*.py (0823-v50!)
        findings.extend(_check_oracle_cli_flags(bundle, solve_sh, solve_txt))

    # 2. Cross-check `/workspace/solution/...` submission output paths declared in instruction.md vs consumed in tests/
    if inst_txt and tests_txt:
        inst_paths = {p.rstrip(".,;:`'\")") for p in _extract_workspace_paths(inst_txt)}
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
