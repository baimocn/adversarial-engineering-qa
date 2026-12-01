#!/usr/bin/env python3
"""Gate 2 (Candidate-Visible Contract vs Verifier AST Surface Gate, v4.1):
1. Parses `environment/.dockerignore` + `environment/Dockerfile` COPY/ADD to compute `V_public` accurately.
2. Extracts all hard-gate / rejection branches AND numeric capacity limits (`MAX_*_BYTES`, `_MAX_CKPT_BYTES`,
   `MAX_*_NODES`, `MAX_*_ENTRIES`, etc.) from `tests/*.py` via Python AST.
3. Deterministically flags high-incidence contract mismatches:
   - File-vs-Directory scope overreach in `os.walk` (0823 F2 pattern);
   - Character-vs-UTF-8-byte length mismatch (2001 pattern);
   - Undisclosed capacity hard thresholds (0340-v33 pattern);
   - Private file leakage into `environment/Dockerfile` (respecting `.dockerignore`).
4. Exports structured `contract_surface` digest for L2 strong-model adversarial verification.
"""
from __future__ import annotations

import ast
import fnmatch
from pathlib import Path
import re
from typing import Any

from common import GateFinding, TaskBundle, find_regex_lines


def _parse_dockerignore(path: Path) -> list[tuple[bool, str]]:
    if not path.is_file():
        return []
    rules: list[tuple[bool, str]] = []
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        neg = s.startswith("!")
        pat = s[1:].strip() if neg else s
        if pat:
            rules.append((neg, pat.rstrip("/")))
    return rules


def _is_ignored_by_dockerignore(rel_path: str, rules: list[tuple[bool, str]]) -> bool:
    ignored = False
    norm = rel_path.strip("./")
    for neg, pat in rules:
        if (
            fnmatch.fnmatch(norm, pat)
            or fnmatch.fnmatch(norm, f"{pat}/*")
            or norm == pat
            or norm.startswith(pat + "/")
        ):
            ignored = not neg
    return ignored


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


def _eval_numeric_const(node: ast.AST) -> int | float | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        v = _eval_numeric_const(node.operand)
        return -v if v is not None else None
    if isinstance(node, ast.BinOp):
        lv = _eval_numeric_const(node.left)
        rv = _eval_numeric_const(node.right)
        if lv is None or rv is None:
            return None
        if isinstance(node.op, ast.Mult):
            return lv * rv
        if isinstance(node.op, ast.Pow) and abs(rv) <= 64:
            return lv**rv
        if isinstance(node.op, ast.Add):
            return lv + rv
        if isinstance(node.op, ast.Sub):
            return lv - rv
    return None


def _number_disclosed_in_text(val: int | float, text: str) -> bool:
    """Check whether numeric threshold `val` (or its standard MiB/GiB/MB/GB equivalents) appears in text."""
    candidates: set[str] = set()
    if isinstance(val, int) or float(val).is_integer():
        iv = int(val)
        candidates.add(str(iv))
        candidates.add(f"{iv:,}")
        candidates.add(f"{iv:_}")
        for unit_bytes, unit_names in [
            (1024**3, ("gib", "gb")),
            (1000**3, ("gb",)),
            (1024**2, ("mib", "mb")),
            (1000**2, ("mb",)),
            (1024, ("kib", "kb")),
        ]:
            if iv >= unit_bytes and iv % unit_bytes == 0:
                q = iv // unit_bytes
                for un in unit_names:
                    candidates.add(f"{q}{un}")
                    candidates.add(f"{q} {un}")
    else:
        candidates.add(str(val))
    low = text.lower()
    return any(c.lower() in low for c in candidates)


def _extract_python_rejection_branches_and_limits(
    text: str, rel_path: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    branches: list[dict[str, Any]] = []
    cap_consts: list[dict[str, Any]] = []
    try:
        tree = ast.parse(text, filename=rel_path)
    except SyntaxError:
        return branches, cap_consts
    lines = text.splitlines()

    def snippet(lineno: int, end_lineno: int | None) -> str:
        lo = max(1, lineno)
        hi = min(len(lines), end_lineno or lineno)
        hi = min(hi, lo + 8)
        return "\n".join(lines[lo - 1 : hi])

    cap_name_rx = re.compile(
        r"^_?(?:MAX|MIN)_[A-Z0-9_]*(?:BYTES|SIZE|CHARS|LEN|LENGTH|NODES|ENTRIES|FILES|CKPT|MODEL_BYTES|SOURCE_BYTES)$"
    )

    for node in tree.body:
        target_name: str | None = None
        val_node: ast.AST | None = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            target_name = node.targets[0].id
            val_node = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            target_name = node.target.id
            val_node = node.value
        if target_name and val_node is not None and cap_name_rx.match(target_name):
            val = _eval_numeric_const(val_node)
            if val is not None and val > 100:
                cap_consts.append({"file": rel_path, "line": node.lineno, "name": target_name, "value": val})

    parent_map: dict[ast.AST, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parent_map[child] = parent

    def _enclosing_if_conditions(node: ast.AST) -> list[str]:
        guards: list[str] = []
        cur = parent_map.get(node)
        while cur is not None and not isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if isinstance(cur, ast.If):
                csrc = ast.get_source_segment(text, cur.test) or lines[cur.lineno - 1].strip()
                guards.append(csrc)
            cur = parent_map.get(cur)
        guards.reverse()
        return guards

    for node in ast.walk(tree):
        if isinstance(node, ast.If):
            body_src = snippet(node.lineno, getattr(node, "end_lineno", node.lineno + 5))
            if re.search(
                r"-10(?:\.0)?\b|GateFail|HardGate|CandidateError|ContractViolation|FormatError|"
                r"FORMAT_ERROR|ARCHITECTURE_ERROR|READOUT_ERROR|QUALITY_GATE|PROVENANCE_ERROR|"
                r"write_candidate_violation|violation|forbidden|disallowed|reject|illegal",
                body_src,
                re.IGNORECASE,
            ):
                cond_src = ast.get_source_segment(text, node.test) or lines[node.lineno - 1].strip()
                outer_guards = _enclosing_if_conditions(node)
                branches.append(
                    {
                        "file": rel_path,
                        "line": node.lineno,
                        "condition": cond_src,
                        "scope": f"conditional ({' && '.join(outer_guards)})" if outer_guards else "unconditional",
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
    return branches, cap_consts


def _has_disk_budget_declaration(text: str) -> bool:
    """Check whether text contains an explicit numeric disk/storage capacity declaration (excluding removal notes)."""
    for line in text.splitlines():
        if re.search(r"移除\s*storage_mb|不支持磁盘限额|removed?\s+storage_mb", line, re.IGNORECASE):
            continue
        if re.search(
            r"(?:disk(?:\s+(?:space|capacity|budget|limit|quota|size))?|storage\s*(?:space|capacity|budget|limit|quota|size|_mb|_gb)|ephemeral[_\s-]*storage|磁盘|硬盘|存储空间|存储容量|可用空间)[^\n;；。]{0,28}\b\d+(?:\.\d+)?\s*(?:gb|gib|mb|mib|tb|tib)\b",
            line,
            re.IGNORECASE,
        ):
            return True
        if re.search(
            r"\b\d+(?:\.\d+)?\s*(?:gb|gib|mb|mib|tb|tib)\b[^\n;；。]{0,24}(?:disk|storage\s*(?:space|capacity|budget|limit|quota)|ephemeral[_\s-]*storage|磁盘|硬盘|存储空间|存储容量)",
            line,
            re.IGNORECASE,
        ):
            return True
        if re.search(r"^\s*storage_mb\s*=\s*\d+", line):
            return True
    return False


def _build_l2_audit_targets(bundle: TaskBundle) -> dict[str, list[str]]:
    """Build structured file target index aligned with the 4 general 0.5.6 L2 audit modules."""
    m1_score: list[str] = []
    m2_contract_dev: list[str] = []
    m3_deps_assets: list[str] = []
    m4_oracle_lineage: list[str] = []

    rel_task = bundle.rel_task_root.rstrip("/")
    for rel in bundle.rel_files:
        low = rel.lower()
        name = Path(rel).name
        if rel.startswith(f"{rel_task}/tests/") and Path(rel).suffix.lower() in {".py", ".sh", ".bash", ".json", ".yaml", ".yml"}:
            if "hidden_assets" in low or "/private/" in low:
                m3_deps_assets.append(rel)
            else:
                m1_score.append(rel)
        elif rel in {f"{rel_task}/instruction.md", f"{rel_task}/task.toml"}:
            m2_contract_dev.append(rel)
        elif rel.startswith(f"{rel_task}/environment/public_eval/") or rel.startswith(f"{rel_task}/environment/starter/"):
            if Path(rel).suffix.lower() in {".py", ".sh", ".bash", ".md", ".json", ".yaml", ".yml"}:
                m2_contract_dev.append(rel)
        elif name == "Dockerfile" or name.endswith(".Dockerfile") or ("requirements" in low or "constraints" in low):
            if "paper_reproduction" not in low:
                m3_deps_assets.append(rel)
        elif rel.startswith(f"{rel_task}/solution/"):
            if Path(rel).suffix.lower() in {".py", ".sh", ".bash", ".md", ".json", ".yaml", ".yml"}:
                m4_oracle_lineage.append(rel)
        elif rel.startswith("expert_evidence/") and any(
            k in low for k in ("best_method/", "best_selection", "mapping.md", "reverify/")
        ):
            if Path(rel).suffix.lower() in {".py", ".sh", ".md", ".json"}:
                m4_oracle_lineage.append(rel)
        elif (rel.startswith("optimization_evidence/") or "paper_reproduction/supplement/" in rel) and Path(rel).suffix.lower() in {".md", ".json"}:
            if len(m4_oracle_lineage) < 40:
                m4_oracle_lineage.append(rel)

    return {
        "m1_score_paths": m1_score[:30],
        "m2_contract_and_dev": m2_contract_dev[:30],
        "m3_deps_and_assets": m3_deps_assets[:30],
        "m4_oracle_and_lineage": m4_oracle_lineage[:40],
    }


def run_gate_contract_surface(bundle: TaskBundle) -> tuple[list[GateFinding], dict[str, Any]]:
    findings: list[GateFinding] = []
    surface: dict[str, Any] = {
        "instruction_path": None,
        "v_public_copies": [],
        "capacity_constants": [],
        "verifier_rejection_branches": [],
        "l2_audit_targets": _build_l2_audit_targets(bundle),
    }

    inst_path = bundle.task_root / "instruction.md"
    inst_text = bundle.read_text_safe(inst_path) or ""
    if inst_path.is_file():
        surface["instruction_path"] = bundle.rel(inst_path)

    # 0. Universal 0.5.6 QA15: Disk/Storage capacity declaration across ACTIVE task contract
    # (task.toml + instruction.md + active task_root docs — NEVER historical expert_evidence/ logs)
    toml_text = bundle.read_text_safe(bundle.task_toml_path) or "" if bundle.task_toml_path else ""
    resource_texts = [toml_text, inst_text]
    rel_task_prefix = bundle.rel_task_root.rstrip("/") + "/"
    for p in bundle.files:
        rel_p = bundle.rel(p)
        if p.suffix.lower() == ".md" and rel_p.startswith(rel_task_prefix):
            if any(k in p.name.lower() for k in ("资源", "resource", "budget")):
                t = bundle.read_text_safe(p)
                if t:
                    resource_texts.append(t)
    if (bundle.task_toml_path or inst_path.is_file()) and not any(_has_disk_budget_declaration(t) for t in resource_texts):
        findings.append(
            GateFinding(
                gate="G2_contract_surface",
                check_id="QA15",
                rule="resource_limit",
                severity="P1",
                title="task.toml 与题面文档均未检出 Work/Judge 磁盘容量声明",
                reason=(
                    "在 task.toml、instruction.md 及资源说明文档中均未检测到明确的磁盘/存储容量预算数值；"
                    "现行 0.5.6 QA15 要求声明包含磁盘在内的必需资源上限（因旧 precheck 拒收 task.toml 的 storage_mb，移除后容易导致题面侧一并漏声明）。"
                ),
                remediation="在 instruction.md（及 task.toml 注释或资源说明）中明确 Work 与 Verifier 环境的可用磁盘容量预算。",
                evidence=[bundle.rel(bundle.task_toml_path or inst_path) + ":1"],
                track="static_056",
            )
        )

    # 1. Inspect environment/Dockerfile & .dockerignore for V_public and private leakage
    env_df = bundle.task_root / "environment" / "Dockerfile"
    env_df_text = bundle.read_text_safe(env_df) or ""
    dockerignore_rules = _parse_dockerignore(bundle.task_root / "environment" / ".dockerignore")
    if not dockerignore_rules:
        dockerignore_rules = _parse_dockerignore(bundle.task_root / ".dockerignore")

    if env_df.is_file() and env_df_text:
        rel_env_df = bundle.rel(env_df)
        copies = _extract_dockerfile_copies(env_df_text)
        surface["v_public_copies"] = copies
        for cp in copies:
            for src in cp["sources"]:
                norm = src.strip("./")
                if norm in {"", "."}:
                    # Valid if environment/ build context doesn't contain tests/solution, OR .dockerignore blocks both
                    env_has_private = (env_df.parent / "tests").exists() or (env_df.parent / "solution").exists()
                    ignored_private = _is_ignored_by_dockerignore("tests", dockerignore_rules) and _is_ignored_by_dockerignore(
                        "solution", dockerignore_rules
                    )
                    if env_has_private and not ignored_private:
                        findings.append(
                            GateFinding(
                                gate="G2_contract_surface",
                                check_id="QA20",
                                rule="private_boundary",
                                severity="P0",
                                title="Agent Dockerfile COPY . 未隔离私有 tests/ 或 solution/",
                                reason=f"{rel_env_df}:{cp['line']} 执行 `{cp['raw']}` 且构建上下文含私有目录未被 .dockerignore 排除。",
                                remediation="在 .dockerignore 排除 tests/ 与 solution/，或仅显式 COPY 公开目录。",
                                evidence=[f"{rel_env_df}:{cp['line']}"],
                            )
                        )
                elif norm.startswith("tests") or norm.startswith("solution"):
                    findings.append(
                        GateFinding(
                            gate="G2_contract_surface",
                            check_id="QA20",
                            rule="private_boundary",
                            severity="P0",
                            title="Agent 构建镜像显式拷入私有评测或标准答案目录",
                            reason=(
                                f"{rel_env_df}:{cp['line']} 执行了 `{cp['raw']}`，"
                                f"源路径 `{src}` 直接将 tests/ 或 solution/ 暴露进候选可见镜像 V_public。"
                            ),
                            remediation="在 environment/Dockerfile 中仅精确 COPY 候选允许访问的公开目录。",
                            evidence=[f"{rel_env_df}:{cp['line']}"],
                        )
                    )

    # 2. Extract AST rejection surface & capacity constants in tests/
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
            branches, cap_consts = _extract_python_rejection_branches_and_limits(py_txt, rel_py)
            surface["verifier_rejection_branches"].extend(branches)
            surface["capacity_constants"].extend(cap_consts)

            # Check 2C: Undisclosed numeric capacity limits in tests/ (0340-v33 class)
            if inst_text:
                for cc in cap_consts:
                    if not _number_disclosed_in_text(cc["value"], inst_text):
                        findings.append(
                            GateFinding(
                                gate="G2_contract_surface",
                                check_id="QA11",
                                rule="task_contract",
                                severity="P1",
                                title=f"评测脚本定义容量硬上限 `{cc['name']}={cc['value']}` 但题面未检出对应披露",
                                reason=(
                                    f"{rel_py}:{cc['line']} 定义了容量常量 `{cc['name']} = {cc['value']}`，"
                                    "但 instruction.md 中未匹配到该数值及其常见 MiB/GiB 等价表示；"
                                    "若该常量参与候选拒绝（-10），将构成未公开硬上限（QA11，如 0340-v33 被打回案例）。"
                                ),
                                remediation="若该阈值参与候选判罚，请在 instruction.md 明确公开该上限及计量口径（或放宽/移除隐藏门槛）。",
                                evidence=[f"{rel_py}:{cc['line']}", f"{bundle.rel(inst_path)}:1"],
                            )
                        )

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

            # Check 2A: os.walk dirs + files name-guard overreach (0823 F2 real bug class)
            for node in ast.walk(tree):
                if isinstance(node, ast.For) and isinstance(node.target, ast.Tuple) and len(node.target.elts) == 3:
                    iter_src = ast.get_source_segment(py_txt, node.iter) or ""
                    root_var = (ast.get_source_segment(py_txt, node.target.elts[0]) or "").strip()
                    dir_var = (ast.get_source_segment(py_txt, node.target.elts[1]) or "").strip()
                    file_var = (ast.get_source_segment(py_txt, node.target.elts[2]) or "").strip()
                    is_walk_tuple = (
                        "walk" in iter_src.lower()
                        or ({dir_var.lower(), file_var.lower()} <= {"dirs", "dirnames", "files", "filenames"})
                    )
                    if not (is_walk_tuple and dir_var and file_var and mentions_file_name_only):
                        continue
                    loop_src = ast.get_source_segment(py_txt, node) or ""
                    combined_hit = bool(
                        re.search(
                            rf"\b{re.escape(dir_var)}\s*\+\s*{re.escape(file_var)}\b|chain\(\s*{re.escape(dir_var)}\s*,\s*{re.escape(file_var)}",
                            loop_src,
                        )
                    )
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
                                    if re.search(
                                        r"name|private|forbid|pattern|regex|match|startswith|endswith",
                                        cond_s,
                                        re.IGNORECASE,
                                    ) and re.search(r"raise\s+\w+|return\s+-10|fail\(", body_s):
                                        subloop_hit_line = stmt.lineno
                                        break
                    if combined_hit or subloop_hit_line is not None:
                        hit_ln = subloop_hit_line or node.lineno
                        findings.append(
                            GateFinding(
                                gate="G2_contract_surface",
                                check_id="QA11",
                                rule="task_contract",
                                severity="P1",
                                title="文件名守卫超范围拦截了子目录名（QA11 守卫扩圈隐患）",
                                reason=(
                                    f"{rel_py}:{hit_ln} 在目录树遍历 (`{root_var}, {dir_var}, {file_var}`) 中对子目录名 `{dir_var}` "
                                    "执行了词汇/命名拒绝拦截，但 instruction.md 仅声明了对文件名（file's name / filename）的限制，未声明目录名同样受限。"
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
