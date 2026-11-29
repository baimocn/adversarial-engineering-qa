#!/usr/bin/env python3
"""Gate 2 (Candidate-Visible Contract vs Verifier AST Surface Gate):
1. Computes candidate-visible files `V_public` from `environment/Dockerfile` COPY/ADD instructions.
2. Extracts all hard-gate / rejection branches in `tests/*.py` via Python AST.
3. Deterministically flags high-incidence contract mismatches:
   - File-vs-Directory scope overreach in `os.walk` (e.g., instruction says "file's name" while grader checks `dirs` too — 0823 F2 pattern).
   - Character-vs-UTF-8-byte length mismatch (`len(s)` vs `len(s.encode())` / `st_size` — 2001 pattern).
   - Private file leakage into `environment/Dockerfile` (`tests/`, `solution/`, ground-truth answers).
4. Exports structured `contract_surface` digest for L2 strong-model adversarial semantic verification.
"""
from __future__ import annotations

import ast
from pathlib import Path
import re
from typing import Any

from common import GateFinding, TaskBundle, find_regex_lines


def _extract_dockerfile_copies(dockerfile_text: str) -> list[dict[str, Any]]:
    copies: list[dict[str, Any]] = []
    logical_line = ""
    start_ln = 1
    for idx, raw in enumerate(dockerfile_text.splitlines(), start=1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if not logical_line:
            start_ln = idx
        if stripped.endswith("\\"):
            logical_line += stripped[:-1] + " "
            continue
        logical_line += stripped
        m = re.match(r"^(COPY|ADD)\s+(.*)$", logical_line, flags=re.IGNORECASE)
        if m:
            rest = re.sub(r"--\S+\s*", "", m.group(2)).strip()
            tokens = rest.split()
            if len(tokens) >= 2:
                copies.append(
                    {
                        "op": m.group(1).upper(),
                        "line": start_ln,
                        "sources": tokens[:-1],
                        "dest": tokens[-1],
                        "raw": logical_line,
                    }
                )
        logical_line = ""
    return copies


def _extract_python_rejection_branches(py_path: Path, text: str, rel_path: str) -> list[dict[str, Any]]:
    branches: list[dict[str, Any]] = []
    try:
        tree = ast.parse(text, filename=rel_path)
    except SyntaxError:
        return branches
    lines = text.splitlines()

    def snippet(lineno: int, end_lineno: int | None) -> str:
        lo = max(1, lineno)
        hi = min(len(lines), end_lineno or lineno)
        hi = min(hi, lo + 8)
        return "\n".join(lines[lo - 1 : hi])

    for node in ast.walk(tree):
        if isinstance(node, ast.If):
            body_src = snippet(node.lineno, getattr(node, "end_lineno", node.lineno + 5))
            if re.search(r"-10(?:\.0)?\b|GateFail|HardGate|violation|forbidden|disallowed|reject|illegal", body_src, re.IGNORECASE):
                cond_src = ast.get_source_segment(text, node.test) or lines[node.lineno - 1].strip()
                branches.append(
                    {
                        "file": rel_path,
                        "line": node.lineno,
                        "condition": cond_src,
                        "excerpt": body_src,
                    }
                )
        elif isinstance(node, ast.FunctionDef):
            if re.search(r"gate|check_|validate|forbid|ban|inspect|guard|private", node.name, re.IGNORECASE):
                branches.append(
                    {
                        "file": rel_path,
                        "line": node.lineno,
                        "function": node.name,
                        "excerpt": snippet(node.lineno, getattr(node, "end_lineno", node.lineno + 10)),
                    }
                )
    return branches


def run_gate_contract_surface(bundle: TaskBundle) -> tuple[list[GateFinding], dict[str, Any]]:
    findings: list[GateFinding] = []
    surface: dict[str, Any] = {
        "instruction_path": None,
        "v_public_copies": [],
        "verifier_rejection_branches": [],
    }

    inst_path = bundle.task_root / "instruction.md"
    inst_text = bundle.read_text_safe(inst_path) or ""
    if inst_path.is_file():
        surface["instruction_path"] = bundle.rel(inst_path)

    # 1. Inspect environment/Dockerfile for V_public and private leakage
    env_df = bundle.task_root / "environment" / "Dockerfile"
    env_df_text = bundle.read_text_safe(env_df) or ""
    if env_df.is_file() and env_df_text:
        rel_env_df = bundle.rel(env_df)
        copies = _extract_dockerfile_copies(env_df_text)
        surface["v_public_copies"] = copies
        for cp in copies:
            for src in cp["sources"]:
                norm = src.strip("./")
                if norm in {"", "."} or norm.startswith("tests") or norm.startswith("solution"):
                    findings.append(
                        GateFinding(
                            gate="G2_contract_surface",
                            check_id="QA20",
                            rule="private_boundary",
                            severity="P0",
                            title="Agent 构建镜像疑似拷入私有评测或标准答案目录",
                            reason=(
                                f"{rel_env_df}:{cp['line']} 执行了 `{cp['raw']}`，"
                                f"源路径 `{src}` 可能将 tests/ 或 solution/ 暴露进候选可见镜像 V_public。"
                            ),
                            remediation="在 environment/Dockerfile 中仅精确 COPY 候选允许访问的公开目录，或通过 .dockerignore 严格隔离 tests/ 与 solution/。",
                            evidence=[f"{rel_env_df}:{cp['line']}"],
                        )
                    )

    # 2. Extract AST rejection surface in tests/ and check deterministic contract drifts
    tests_dir = bundle.task_root / "tests"
    if tests_dir.is_dir():
        inst_lower = inst_text.lower()
        mentions_file_name_only = bool(
            re.search(r"\bfile(?:'s)?\s+name|\bfilename", inst_lower)
            and not re.search(r"\bdirector(?:y|ies)\s+name|\bfolder\s+name|\bfile\s+or\s+directory\s+name", inst_lower)
        )
        mentions_char_limit = bool(re.search(r"\b\d+\s*characters?\b|\bcharacter\s+limit\b", inst_lower))
        mentions_byte_limit = bool(re.search(r"\b\d+\s*bytes?\b|\bbyte\s+limit\b", inst_lower))

        for py_file in sorted(tests_dir.rglob("*.py")):
            py_txt = bundle.read_text_safe(py_file)
            if not py_txt:
                continue
            rel_py = bundle.rel(py_file)
            branches = _extract_python_rejection_branches(py_file, py_txt, rel_py)
            surface["verifier_rejection_branches"].extend(branches)

            # Check 2A: os.walk dirs + files name-guard overreach (0823 F2 real bug class)
            try:
                tree = ast.parse(py_txt, filename=rel_py)
            except SyntaxError as exc:
                findings.append(
                    GateFinding(
                        gate="G2_contract_surface",
                        check_id="QA17",
                        rule="harbor_format",
                        severity="P0",
                        title="评测 Python 脚本存在语法错误",
                        reason=f"{rel_py}:{exc.lineno} 存在 SyntaxError: {exc.msg}",
                        remediation="修复 Python 语法错误并通过 python3 -m py_compile 验证。",
                        evidence=[f"{rel_py}:{exc.lineno or 1}"],
                    )
                )
                continue

            for node in ast.walk(tree):
                if isinstance(node, ast.For) and isinstance(node.target, ast.Tuple) and len(node.target.elts) == 3:
                    iter_src = ast.get_source_segment(py_txt, node.iter) or ""
                    root_var = (ast.get_source_segment(py_txt, node.target.elts[0]) or "").strip()
                    dir_var = (ast.get_source_segment(py_txt, node.target.elts[1]) or "").strip()
                    file_var = (ast.get_source_segment(py_txt, node.target.elts[2]) or "").strip()
                    is_walk_tuple = (
                        "walk" in iter_src
                        or "walk" in iter_src.lower()
                        or ({dir_var.lower(), file_var.lower()} <= {"dirs", "dirnames", "files", "filenames"})
                    )
                    if not (is_walk_tuple and dir_var and file_var and mentions_file_name_only):
                        continue
                    loop_src = ast.get_source_segment(py_txt, node) or ""
                    # Case 1: combined iteration `dirs + files` or `chain(dirs, files)`
                    combined_hit = bool(
                        re.search(
                            rf"\b{re.escape(dir_var)}\s*\+\s*{re.escape(file_var)}\b|chain\(\s*{re.escape(dir_var)}\s*,\s*{re.escape(file_var)}",
                            loop_src,
                        )
                    )
                    # Case 2: separate `for name in dirs:` sub-loop applying lexical name rejection (beyond symlink / entry count)
                    subloop_hit_line: int | None = None
                    for sub in ast.walk(node):
                        if sub is node or not isinstance(sub, ast.For):
                            continue
                        sub_iter = (ast.get_source_segment(py_txt, sub.iter) or "").strip()
                        if sub_iter == dir_var:
                            for stmt in ast.walk(sub):
                                if isinstance(stmt, ast.If):
                                    cond_s = ast.get_source_segment(py_txt, stmt.test) or ""
                                    body_s = ast.get_source_segment(py_txt, stmt) or ""
                                    if "is_symlink" in cond_s or "entries" in cond_s:
                                        continue
                                    if re.search(r"name|private|forbid|pattern|regex|match|startswith|endswith", cond_s, re.IGNORECASE) and re.search(
                                        r"raise\s+\w+|return\s+-10|fail\(", body_s
                                    ):
                                        subloop_hit_line = stmt.lineno
                                        break
                    if combined_hit or subloop_hit_line is not None:
                        hit_ln = subloop_hit_line or node.lineno
                        findings.append(
                            GateFinding(
                                gate="G2_contract_surface",
                                check_id="QA11",
                                rule="task_contract",
                                severity="P0",
                                title="文件名守卫超范围拦截了子目录名（QA11 守卫扩圈隐患）",
                                reason=(
                                    f"{rel_py}:{hit_ln} 在目录树遍历 (`{root_var}, {dir_var}, {file_var}`) 中对子目录名 `{dir_var}` "
                                    "执行了词汇/命名拒绝拦截，但 instruction.md 仅声明了对文件名（file's name / filename）的限制，未声明目录名同样受限。"
                                    "若合法候选创建了含受限词的中间子目录将被误判违规（-10）。"
                                ),
                                remediation="二选一保持契约严格对齐：（1）推荐最小改动：在评测脚本中仅对 files 执行词面守卫，对 dirs 仅保留符号链接与条目上限检查；或（2）在 instruction.md 明确写入 file or directory name。",
                                evidence=[f"{rel_py}:{hit_ln}", f"{bundle.rel(inst_path)}:1"],
                            )
                        )

            # Check 2B: Character vs Byte length mismatch (2001 real bug class)
            if mentions_char_limit and not mentions_byte_limit:
                byte_hits = find_regex_lines(py_txt, r"\.st_size\b|encode\(\s*['\"]utf-?8['\"]\s*\)|read_bytes\(\)")
                if byte_hits:
                    findings.append(
                        GateFinding(
                            gate="G2_contract_surface",
                            check_id="QA11",
                            rule="task_contract",
                            severity="P1",
                            title="题面声明字符数上限但评测脚本疑似按字节数统计",
                            reason=(
                                f"instruction.md 按 characters 描述长度限制且未提 bytes，但 {rel_py}:{byte_hits[0][0]} "
                                f"使用了字节级长度统计 (`{byte_hits[0][1]}`)，非 ASCII 注释或符号会产生字符/字节口径差。"
                            ),
                            remediation="统一 instruction.md 与 tests/ 的长度计量口径（同为 UTF-8 bytes 或同为 Unicode characters）。",
                            evidence=[f"{rel_py}:{byte_hits[0][0]}", f"{bundle.rel(inst_path)}:1"],
                        )
                    )

    return findings, surface
