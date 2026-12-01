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

from common import GateFinding, TaskBundle, find_regex_lines, strip_python_docstrings_and_comments


ANSI_ESCAPE_RX = re.compile(r"\x1b\[[0-9;]*m")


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


def _logs_show_eval_before_final_train(bundle: TaskBundle) -> list[str]:
    """Check whether formal calibration logs in `optimization_evidence/{baseline_runs,reference_runs}/`
    record periodic `eval` BEFORE `train` at the final step (indicating boundary eval ran inside the loop
    prior to the final step's sampling/update)."""
    ev_logs: list[str] = []
    for p in bundle.files:
        if p.name not in {"train.log", "run.log"}:
            continue
        rel_p = bundle.rel(p)
        if not rel_p.startswith("optimization_evidence/"):
            continue
        parts = Path(rel_p).parts
        if not any(seg in parts for seg in ("baseline_runs", "reference_runs")):
            continue
        if any(any(m in seg.lower() for m in ("_retired", "superseded", "historical")) for seg in parts):
            continue
        raw = bundle.read_text_safe(p, max_bytes=4 * 1024 * 1024)
        if not raw:
            continue
        clean = ANSI_ESCAPE_RX.sub("", raw)
        # Match any step/iter marker where `eval ... <N>` immediately precedes `train ... <N>` at the end of training
        pairs = re.findall(
            r"(?:^|\n)\s*eval\b[^\n]*?\b([1-9][0-9,]{2,})\b[^\n]*\n\s*train\b[^\n]*?\b\1\b",
            clean,
            flags=re.IGNORECASE,
        )
        if pairs:
            ev_logs.append(f"{rel_p}:1")
    return ev_logs


def _check_calibration_boundary_eval_order(bundle: TaskBundle) -> list[GateFinding]:
    """Universal 0.5.6-current.2 `current.calibration_boundary_eval_order` check (`G03 / QA02 / QA03 / QA04 / QA13 / QA19`):
    Detects when active training loop code in `solution/` or `environment/starter/` suppresses/defers the final
    boundary evaluation (`step < ...steps` guard on periodic `eval`) across the final sampling/gradient update
    WITHOUT saving & restoring RNG state (`get_rng_state` / `set_rng_state` / `fork_rng`), diverging from
    either a calibrated `workspace/reference/` loop or formal `optimization_evidence/` training logs."""
    findings: list[GateFinding] = []
    if not bundle.task_root.is_dir():
        return findings

    cand_roots = [
        bundle.task_root / "solution",
        bundle.task_root / "environment" / "starter",
    ]
    ref_root = bundle.source_root / "workspace" / "reference"
    log_ev = _logs_show_eval_before_final_train(bundle)

    defer_guard_rx = re.compile(
        r"\bif\b[^\n:]*\beval(?:_next|_flag|_due)?\b[^\n:]*<\s*[A-Za-z0-9_.]*(?:steps|max_steps|total_steps|num_steps|epochs)\b"
    )
    rng_save_rx = re.compile(
        r"\bfork_rng\b|\bget_rng_state\b|\bset_rng_state\b|\brandom\.getstate\b|\brandom\.setstate\b|\bbit_generator\.state\b"
    )

    offending: list[tuple[str, int]] = []
    ref_evidence: list[str] = []

    for croot in cand_roots:
        if not croot.is_dir():
            continue
        for py_f in sorted(croot.rglob("*.py")):
            txt = bundle.read_text_safe(py_f)
            if not txt:
                continue
            cleaned = strip_python_docstrings_and_comments(txt)
            # Must contain both a training loop and an eval method/call that touches env or RNG
            if "def eval" not in cleaned and ".eval(" not in cleaned:
                continue
            if rng_save_rx.search(cleaned):
                continue
            hits = find_regex_lines(cleaned, defer_guard_rx)
            if not hits:
                continue

            # Confirm eval() shares env or consumes RNG (or check reference / formal logs)
            touches_env_or_rng = bool(
                re.search(r"self\.env\.(?:reset|step)\s*\(|np\.random\.|torch\.randn|random\.", cleaned)
            )
            rel_sub = py_f.relative_to(croot)
            ref_differs = False
            if ref_root.is_dir():
                ref_cand = ref_root / rel_sub
                ref_txt = bundle.read_text_safe(ref_cand)
                if ref_txt and not defer_guard_rx.search(strip_python_docstrings_and_comments(ref_txt)):
                    ref_differs = True
                    ref_ev = f"{bundle.rel(ref_cand)}:1"
                    if ref_ev not in ref_evidence:
                        ref_evidence.append(ref_ev)

            if touches_env_or_rng and (ref_differs or log_ev):
                offending.append((bundle.rel(py_f), hits[0][0]))

    if offending:
        ev = [f"{p}:{ln}" for p, ln in offending] + ref_evidence[:2] + log_ev[:3]
        findings.append(
            GateFinding(
                gate="G5_replica_sync",
                check_id="G03",
                rule="reference_calibration",
                severity="P1",
                title=(
                    "训练循环疑似将边界评测推迟跨过末步采样/更新且未见显式 RNG 保存恢复（需 L2 核查同协议等价性）"
                ),
                reason=(
                    f"{', '.join(f'{p}:{ln}' for p, ln in offending)} 通过 `< ...steps` 条件抑制了末步边界 `eval()` 并将其推迟至循环之后，"
                    "但 `eval()` 复用了共享环境或消耗全局随机数且未保存/恢复 RNG 状态，与校准参考或 `optimization_evidence/` 原生日志"
                    "（先 `eval` 后末步采样/`train`）的随机数及环境轨迹不一致，导致历史三 seed 锚点无法证明当前代码同协议 G03。"
                ),
                remediation=(
                    "在 `solution/` 与 `environment/starter/` 训练循环内恢复与校准锚点一致的边界 `eval()`/RNG 顺序（切勿跨过末次采样/更新）；"
                    "如需让公开 Dev 读取完成末次更新后的最终模型，可在循环彻底退出且不再更新参数后另补一次最终 `eval()`。"
                ),
                evidence=ev[:6],
                track="static_056",
            )
        )
    return findings


def _extract_model_cfg_namespace_spec(py_text: str) -> dict[str, object] | None:
    """AST-extract candidate model config `SimpleNamespace(...)` construction in scripts that load a config JSON."""
    if "SimpleNamespace" not in py_text or ".json" not in py_text:
        return None
    try:
        tree = ast.parse(py_text)
    except SyntaxError:
        return None

    for fn in [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]:
        # Collect dict literal & subscript assignments (`dims = {...}`, `dims["k"] = ...`) inside the function
        dict_keys_by_var: dict[str, set[str]] = {}
        for stmt in ast.walk(fn):
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
                tgt = stmt.targets[0]
                if isinstance(tgt, ast.Name) and isinstance(stmt.value, ast.Dict):
                    ks = {k.value for k in stmt.value.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)}
                    dict_keys_by_var.setdefault(tgt.id, set()).update(ks)
                elif (
                    isinstance(tgt, ast.Subscript)
                    and isinstance(tgt.value, ast.Name)
                    and isinstance(tgt.slice, ast.Constant)
                    and isinstance(tgt.slice.value, str)
                ):
                    dict_keys_by_var.setdefault(tgt.value.id, set()).add(tgt.slice.value)

        # Look for `model_cfg = SimpleNamespace(...)` (or `SimpleNamespace` passed to `Model(...)`)
        candidates: list[tuple[int, set[str], bool]] = []
        for stmt in ast.walk(fn):
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                var_name = stmt.targets[0].id
                if "model" in var_name.lower() and isinstance(stmt.value, ast.Call):
                    func = stmt.value.func
                    fname = func.id if isinstance(func, ast.Name) else (func.attr if isinstance(func, ast.Attribute) else "")
                    if fname == "SimpleNamespace":
                        explicit_keys: set[str] = set()
                        has_kwargs_unpack = False
                        for kw in stmt.value.keywords:
                            if kw.arg is None:
                                has_kwargs_unpack = True
                                if isinstance(kw.value, ast.Name):
                                    explicit_keys.update(dict_keys_by_var.get(kw.value.id, set()))
                            else:
                                explicit_keys.add(kw.arg)
                        candidates.append((stmt.lineno, explicit_keys, has_kwargs_unpack))
        if candidates:
            lineno, explicit_keys, has_kwargs_unpack = candidates[-1]
            return {"line": lineno, "keys": explicit_keys, "has_kwargs_unpack": has_kwargs_unpack}
    return None


def _extract_top_numeric_caps(py_text: str) -> dict[str, int | float]:
    caps: dict[str, int | float] = {}
    try:
        tree = ast.parse(py_text)
    except SyntaxError:
        return caps
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if re.match(r"^(?:MAX_|MIN_|.*_LIMIT$)", name):
                try:
                    val = ast.literal_eval(node.value)
                    if isinstance(val, (int, float)) and not isinstance(val, bool):
                        caps[name] = val
                except Exception:
                    pass
    return caps


def _check_public_dev_verifier_symmetry(bundle: TaskBundle) -> list[GateFinding]:
    """Heuristic P1 check: compare public Dev scripts (`environment/**/evaluate*.py`, `public_eval/*.py`)
    against formal Verifier scripts (`tests/*.py`) for config passthrough/injection & shared contract drift."""
    findings: list[GateFinding] = []
    env_dir = bundle.task_root / "environment"
    tests_dir = bundle.task_root / "tests"
    if not env_dir.is_dir() or not tests_dir.is_dir():
        return findings

    dev_evals = sorted(p for p in env_dir.rglob("evaluate*.py") if p.is_file())
    test_pys = sorted(p for p in tests_dir.glob("*.py") if p.is_file())

    # 1. Config `SimpleNamespace` symmetry between public Dev `evaluate*.py` and formal `tests/*.py`
    ver_specs: list[tuple[str, dict[str, object]]] = []
    for tp in test_pys:
        txt = bundle.read_text_safe(tp)
        spec = _extract_model_cfg_namespace_spec(txt) if txt else None
        if spec:
            ver_specs.append((bundle.rel(tp), spec))

    if ver_specs and dev_evals:
        ver_rel, ver_spec = ver_specs[0]
        ver_keys = set(ver_spec["keys"])  # type: ignore[arg-type]
        ver_unpack = bool(ver_spec["has_kwargs_unpack"])
        for dp in dev_evals:
            dtxt = bundle.read_text_safe(dp)
            dspec = _extract_model_cfg_namespace_spec(dtxt) if dtxt else None
            if not dspec:
                continue
            dev_rel = bundle.rel(dp)
            dev_keys = set(dspec["keys"])  # type: ignore[arg-type]
            dev_unpack = bool(dspec["has_kwargs_unpack"])
            missing_keys = sorted(ver_keys - dev_keys)
            if missing_keys or (ver_unpack and not dev_unpack):
                findings.append(
                    GateFinding(
                        gate="G5_replica_sync",
                        check_id="QA11",
                        rule="public_dev",
                        severity="P1",
                        title="公开 Dev 评测入口与正式 Verifier 的候选模型配置透传/协议注入疑似不对称",
                        reason=(
                            f"`{dev_rel}:{dspec['line']}` 构造 `model_cfg` 时"
                            + (f"缺少正式侧 `{ver_rel}:{ver_spec['line']}` 注入的键 `{missing_keys}`" if missing_keys else "")
                            + ("；" if missing_keys and (ver_unpack and not dev_unpack) else "")
                            + (
                                f"未使用 `**dict` 透传候选 JSON 自定义超参字段（正式侧 `{ver_rel}:{ver_spec['line']}` 支持动态透传）"
                                if (ver_unpack and not dev_unpack)
                                else ""
                            )
                            + "，可能导致合法使用自定义超参或协议属性（如 `seq_len`）的模型在公开 Dev 崩溃。"
                        ),
                        remediation=(
                            f"将 `{dev_rel}` 的候选配置构造对齐 `{ver_rel}`（保留默认键、透传非协议自定义键并锁定协议键），"
                            "若该文件属 `TRUSTED_HASHES` 冻结面请同步刷新对应 SHA-256。"
                        ),
                        evidence=[f"{dev_rel}:{dspec['line']}", f"{ver_rel}:{ver_spec['line']}"],
                        track="static_056",
                    )
                )

    # 2. Shared contract module constant drift (`environment/public_eval/<name>.py` vs `tests/<name>.py`)
    pub_eval_dir = env_dir / "public_eval"
    if pub_eval_dir.is_dir():
        for pub_py in sorted(pub_eval_dir.glob("*.py")):
            if pub_py.name.startswith("evaluate"):
                continue
            test_py = tests_dir / pub_py.name
            if not test_py.is_file():
                continue
            ptxt = bundle.read_text_safe(pub_py) or ""
            ttxt = bundle.read_text_safe(test_py) or ""
            pcaps = _extract_top_numeric_caps(ptxt)
            tcaps = _extract_top_numeric_caps(ttxt)
            common_names = sorted(set(pcaps) & set(tcaps))
            mismatched = [k for k in common_names if pcaps[k] != tcaps[k]]
            only_in_tests = sorted(set(tcaps) - set(pcaps))
            if mismatched or only_in_tests:
                findings.append(
                    GateFinding(
                        gate="G5_replica_sync",
                        check_id="QA11",
                        rule="public_dev",
                        severity="P1",
                        title=f"公开评测模块 public_eval/{pub_py.name} 与 tests/{test_py.name} 顶层限额常量不一致",
                        reason=(
                            f"`{bundle.rel(pub_py)}` 与 `{bundle.rel(test_py)}` 同名契约模块出现常量漂移："
                            f"值冲突 `{mismatched}`，仅正式侧存在 `{only_in_tests}`。"
                        ),
                        remediation="同步 `environment/public_eval/` 与 `tests/` 同名契约副本中的限额常量与校验规则。",
                        evidence=[f"{bundle.rel(pub_py)}:1", f"{bundle.rel(test_py)}:1"],
                        track="static_056",
                    )
                )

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

        # 1C. Heuristic advisory (P1): GPU task (`gpus > 0`) whose `solution/solve.sh` hardcodes CPU default (`DEVICE=cpu` / `--device cpu`)
        env_sec = bundle.task_config.get("environment")
        req_gpus = env_sec.get("gpus", 0) if isinstance(env_sec, dict) else 0
        if isinstance(req_gpus, int) and not isinstance(req_gpus, bool) and req_gpus > 0:
            cpu_def_hits = [
                h
                for h in find_regex_lines(
                    solve_txt,
                    r"\bDEVICE\s*=\s*['\"]?\$\{DEVICE:-cpu\}['\"]?|\bDEVICE\s*=\s*['\"]?cpu['\"]?\b|--device(?:=|\s+)['\"]?cpu['\"]?\b",
                )
                if not h[1].startswith("#")
            ]
            if cpu_def_hits:
                findings.append(
                    GateFinding(
                        gate="G5_replica_sync",
                        check_id="H01",
                        rule="oracle",
                        severity="P1",
                        title="GPU 题包 (gpus > 0) 的 Oracle 入口 solution/solve.sh 疑似默认指定 CPU 执行",
                        reason=(
                            f"{rel_solve}:{cpu_def_hits[0][0]} 出现 `{cpu_def_hits[0][1]}`，而 `task.toml` 申请了 `gpus = {req_gpus}`；"
                            "若无参执行 `solve.sh` 时覆盖了训练脚本的 CUDA 自动探测，可能闲置 GPU 并在 1h 预检或 2h 预算内超时/欠训练。"
                        ),
                        remediation="请 L2 核实该脚本是否为纯轻量组装/后处理；若执行真实模型训练，默认应自动使用可用 CUDA 设备。",
                        evidence=[f"{rel_solve}:{cpu_def_hits[0][0]}"],
                        track="static_056",
                    )
                )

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

    # 4. Check calibration boundary eval / RNG order equivalence (0.5.6-current.2 G03)
    findings.extend(_check_calibration_boundary_eval_order(bundle))

    # 5. Cross-check GPU model declarations in `instruction.md` vs `task.toml` `gpu_types` (0.5.6-current.2 QA05/QA11)
    if inst_txt and bundle.task_toml_path is not None:
        declared_gpus: list[str] = []
        for sec_name in ("environment", "agent", "verifier"):
            sec = cfg.get(sec_name)
            if isinstance(sec, dict):
                for sub in (sec, sec.get("environment") if isinstance(sec.get("environment"), dict) else {}):
                    gtypes = sub.get("gpu_types")
                    if isinstance(gtypes, list):
                        for g in gtypes:
                            if isinstance(g, str) and g.strip():
                                declared_gpus.append(g.strip().upper())
        if declared_gpus:
            known_gpu_rx = re.compile(
                r"\b(H20|H100|H800|A100|A800|L20|L40S?|V100|RTX\s*\d{4}(?:\s*(?:SUPER|TI))?)\b",
                re.IGNORECASE,
            )
            rel_inst = bundle.rel(inst_path)
            rel_toml = bundle.rel(bundle.task_toml_path)
            for ln_i, raw_ln in enumerate(inst_txt.splitlines(), start=1):
                if re.search(r"未实测|历史|旧版|never\s+tested|historical", raw_ln, re.IGNORECASE):
                    continue
                if not re.search(r"\bGPU\b|显存|卡型|gpu_types", raw_ln, re.IGNORECASE):
                    continue
                mentioned = [re.sub(r"\s+", " ", m.group(1)).upper() for m in known_gpu_rx.finditer(raw_ln)]
                contradicted = [
                    mg for mg in mentioned if not any(mg == dg or dg.startswith(mg + "-") for dg in declared_gpus)
                ]
                if contradicted:
                    findings.append(
                        GateFinding(
                            gate="G5_replica_sync",
                            check_id="QA05",
                            rule="task_contract",
                            severity="P1",
                            title=(
                                f"instruction.md 提及的 GPU 卡型 ({', '.join(contradicted)}) 未出现在 task.toml gpu_types 中（需核对语境）"
                            ),
                            reason=(
                                f"{rel_inst}:{ln_i} 向候选者声明了 `{', '.join(contradicted)}`，"
                                f"但 `{rel_toml}` 实际生效的 `gpu_types` 为 `{sorted(set(declared_gpus))}`，公开资源合同与生效配置冲突。"
                            ),
                            remediation=f"同步 `{rel_inst}:{ln_i}` 的 GPU 句使其与 `{rel_toml}` 的 `gpu_types` 完全一致。",
                            evidence=[f"{rel_inst}:{ln_i}", f"{rel_toml}:1"],
                            track="static_056",
                        )
                    )
                    break

    # 4. Public Dev vs formal Verifier config passthrough & shared contract symmetry (v4.6.1 P1 advisory)
    findings.extend(_check_public_dev_verifier_symmetry(bundle))

    return findings
