#!/usr/bin/env python3
"""Gate 3 (Four-Branch Fault Attribution & Static Runtime Safety Gate, v4.3):
General, task-agnostic Python AST & POSIX static safety checks aligned with official `score_paths`:
1. CRLF (`\\r\\n`) line endings in `.sh` / `.bash` scripts (`tests/`/`solution/` P0, others P1).
2. Python lexical-scope nested `def` called BEFORE its `def` statement binds (including inside
   `for`/`if`/`with`/`try`/`while` compound statements that share the enclosing function's scope).
3. `subprocess.Popen(..., stdout=PIPE/stderr=PIPE)` blocking-wait-before-drain deadlock detection:
   checks statement ordering of `.wait()` or `while ... .poll() is None:` BEFORE `.communicate()`,
   while properly recognizing concurrent draining (`Thread`/`Drainer`/`selectors` or single-pipe `readline()`).
4. POSIX privilege-drop parent traversal safety: `tempfile.mkdtemp()` creates mode `0700` owned by root;
   passing paths under it to a privilege-dropped child (`user=`/`nobody`/`setuid`) without `chmod` fails with `EACCES`.
5. Four-branch reward protocol invariants:
   - Broad `except` penalizing `-10` without distinguishing candidate exceptions;
   - Trusted / `InfraError` / broad `except` emitting `0.0` into formal reward;
   - Non-numeric `{"error": ...}` sentinel objects written to formal reward output;
   - Mixed candidate penalty sentinels (`-1` alongside `-10`) in the same verifier;
   - Candidate-controlled stdout/log keyword spoofing for infra exemption;
   - Non-finite (`NaN`/`Inf`) score propagation;
   - `tests/test.sh` stale reward cleanup before verifier invocation & strict `set -e`.
"""
from __future__ import annotations

import ast
from pathlib import Path
import re

from common import GateFinding, TaskBundle, find_regex_lines, strip_python_docstrings_and_comments


def _collect_lexical_nested_defs(body: list[ast.stmt], out: dict[str, int]) -> None:
    """Recursively collect local `def` bindings in the SAME lexical function scope.
    Descends into compound control-flow statements (`For`, `If`, `With`, `Try`, `While`, `Match`)
    because Python shares the enclosing function's local namespace across those blocks, while
    stopping at inner `FunctionDef`, `AsyncFunctionDef`, and `ClassDef` scope boundaries.
    """
    for stmt in body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.setdefault(stmt.name, stmt.lineno)
            continue
        if isinstance(stmt, ast.ClassDef):
            continue
        for attr in ("body", "orelse", "finalbody"):
            sub = getattr(stmt, attr, None)
            if isinstance(sub, list):
                _collect_lexical_nested_defs(sub, out)
        handlers = getattr(stmt, "handlers", None)
        if isinstance(handlers, list):
            for h in handlers:
                if isinstance(getattr(h, "body", None), list):
                    _collect_lexical_nested_defs(h.body, out)
        cases = getattr(stmt, "cases", None)
        if isinstance(cases, list):
            for c in cases:
                if isinstance(getattr(c, "body", None), list):
                    _collect_lexical_nested_defs(c.body, out)


def _check_nested_def_before_binding(tree: ast.AST, rel_py: str) -> list[GateFinding]:
    """Detect synchronous call to a local nested `def` inside an enclosing function BEFORE its `def` line."""
    findings: list[GateFinding] = []
    seen_pairs: set[tuple[int, int]] = set()

    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        nested_defs: dict[str, int] = {}
        _collect_lexical_nested_defs(fn.body, nested_defs)
        if not nested_defs:
            continue

        def _visit_sync(node: ast.AST) -> None:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                return
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                cname = node.func.id
                def_ln = nested_defs.get(cname)
                if def_ln is not None and node.lineno < def_ln and (node.lineno, def_ln) not in seen_pairs:
                    seen_pairs.add((node.lineno, def_ln))
                    findings.append(
                        GateFinding(
                            gate="G3_fault_attribution",
                            check_id="F03",
                            rule="runtime_failure",
                            severity="P0",
                            title=f"Python 局部嵌套函数 `{cname}` 在 def 绑定前被同步调用（UnboundLocalError）",
                            reason=(
                                f"{rel_py}:{node.lineno} 在外层函数 `{fn.name}` 同一词法作用域内同步调用了局部函数 `{cname}()`，"
                                f"但 `def {cname}` 直到第 {def_ln} 行才执行绑定，首次命中该路径将必然抛出 `UnboundLocalError`。"
                            ),
                            remediation=f"将 `def {cname}` 移至首次调用（第 {node.lineno} 行）之前，或提升为模块级辅助函数。",
                            evidence=[f"{rel_py}:{node.lineno}", f"{rel_py}:{def_ln}"],
                            track="static_056",
                        )
                    )
            for child in ast.iter_child_nodes(node):
                _visit_sync(child)

        for stmt in fn.body:
            _visit_sync(stmt)

    return findings


def _check_popen_pipe_wait_deadlock(tree: ast.AST, txt: str, rel_py: str) -> list[GateFinding]:
    """Detect `Popen(..., stdout/stderr=PIPE)` followed by blocking wait (`.wait()` or `while ... .poll() is None`)
    BEFORE `.communicate()` without concurrent draining."""
    findings: list[GateFinding] = []
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        fn_src = ast.get_source_segment(txt, fn) or ""
        if "Popen" not in fn_src or "PIPE" not in fn_src:
            continue

        # Locate Popen calls with stdout=PIPE and/or stderr=PIPE
        pipe_popen_line: int | None = None
        pipes_stdout = False
        pipes_stderr = False
        for node in ast.walk(fn):
            if isinstance(node, ast.Call):
                call_src = ast.get_source_segment(txt, node) or ""
                if "Popen" in call_src:
                    has_so = bool(re.search(r"\bstdout\s*=\s*(?:subprocess\.)?PIPE\b", call_src))
                    has_se = bool(re.search(r"\bstderr\s*=\s*(?:subprocess\.)?PIPE\b", call_src))
                    if has_so or has_se:
                        pipe_popen_line = node.lineno
                        pipes_stdout = has_so
                        pipes_stderr = has_se
                        break
        if pipe_popen_line is None:
            continue

        # Recognize real concurrent draining mechanisms (background thread/drainer/selectors/asyncio)
        if re.search(
            r"\bThread\s*\(|Drainer\b|_drain|selectors\b|select\.select\b|ThreadPoolExecutor\b|asyncio\b",
            fn_src,
        ):
            continue

        # Recognize synchronous protocol streaming when ONLY stdout is piped (stderr redirected to file/DEVNULL)
        # and the function actively reads stdout line-by-line before waiting in cleanup.
        if pipes_stdout and not pipes_stderr and re.search(
            r"\.stdout\.readline\b|\.stdout\.read\b|for\s+\w+\s+in\s+\w+\.stdout\b|_read_\w*response\b",
            fn_src,
        ):
            continue

        # Collect earliest blocking wait line (`.wait(` OR `while ... .poll() is None:`) AFTER pipe_popen_line
        wait_lines: list[int] = []
        comm_lines: list[int] = []
        for node in ast.walk(fn):
            lineno = getattr(node, "lineno", 0)
            if lineno <= pipe_popen_line:
                continue
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr == "wait":
                    wait_lines.append(lineno)
                elif node.func.attr == "communicate":
                    comm_lines.append(lineno)
            elif isinstance(node, ast.While):
                test_src = ast.get_source_segment(txt, node.test) or ""
                if ".poll()" in test_src:
                    # Ensure loop body does not drain stdout/stderr
                    body_src = ast.get_source_segment(txt, node) or ""
                    if not re.search(r"\.read(?:line|1)?\(|select\.select|selectors", body_src):
                        wait_lines.append(lineno)

        if not wait_lines:
            continue
        earliest_wait = min(wait_lines)
        earliest_comm = min(comm_lines) if comm_lines else None
        if earliest_comm is not None and earliest_comm < earliest_wait:
            continue

        findings.append(
            GateFinding(
                gate="G3_fault_attribution",
                check_id="H04",
                rule="runtime_failure",
                severity="P0",
                title=f"函数 `{fn.name}` 在排空管道前先阻塞/轮询等待子进程退出（PIPE 缓冲区阻塞与假超时误判风险）",
                reason=(
                    f"{rel_py}:{pipe_popen_line} 将子进程 stdout/stderr 接到 PIPE，随后在第 {earliest_wait} 行先执行阻塞/轮询等待"
                    + (f"（早于第 {earliest_comm} 行的 `.communicate()`）" if earliest_comm else "（且未见 `.communicate()`）")
                    + "，未见并发排空线程或流式读取；一旦合法候选在导入或运行期输出超过约 64KB 管道缓冲，子进程即被写阻塞，导致永久卡死或拖满超时阈值后被误判为候选超时/违规（-10）。"
                ),
                remediation="改用后台排空线程、`proc.communicate(timeout=...)` 或重定向至临时文件，禁止对未排空的 PIPE 子进程先 `.wait()` / `while proc.poll()` 后读取。",
                evidence=[f"{rel_py}:{pipe_popen_line}", f"{rel_py}:{earliest_wait}"],
                track="static_056",
            )
        )
    return findings


def _check_mkdtemp_privilege_drop_traversal(tree: ast.AST, txt: str, rel_py: str) -> list[GateFinding]:
    """POSIX universal invariant: `tempfile.mkdtemp()` always creates mode `0700` owned by the caller (root in containers).
    Passing paths inside that directory to a privilege-dropped child (`user=`/`nobody`/`setuid`) without `chmod` on
    the parent directory causes guaranteed `PermissionError (EACCES)` for every legitimate candidate."""
    findings: list[GateFinding] = []
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        fn_src = ast.get_source_segment(txt, fn) or ""
        if "mkdtemp" not in fn_src:
            continue
        drops_priv = bool(
            re.search(
                r"\buser\s*=|\bsetuid\b|\bsetresuid\b|nobody|_candidate_user_kwargs|user_kwargs",
                fn_src,
            )
        )
        if not drops_priv:
            continue
        for node in ast.walk(fn):
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                val_src = ast.get_source_segment(txt, node.value) or ""
                if "mkdtemp(" in val_src:
                    var_name = node.targets[0].id
                    chmod_rx = rf"(?:os\.chmod\s*\(\s*{re.escape(var_name)}\b|\b{re.escape(var_name)}\.chmod\s*\(|Path\s*\(\s*{re.escape(var_name)}\s*\)\.chmod\s*\()"
                    chown_rx = rf"os\.chown\s*\(\s*{re.escape(var_name)}\b|shutil\.chown\s*\(\s*{re.escape(var_name)}\b"
                    if re.search(chmod_rx, fn_src) or re.search(chown_rx, fn_src):
                        continue
                    # Only flag if the mkdtemp dir (or a path derived from it) is actually passed to the child
                    # via cmd/cwd/env (not merely opened by parent for an inherited log fd).
                    derived_vars = {var_name}
                    for sub in ast.walk(fn):
                        if isinstance(sub, ast.Assign) and len(sub.targets) == 1 and isinstance(sub.targets[0], ast.Name):
                            sval = ast.get_source_segment(txt, sub.value) or ""
                            if any(re.search(rf"\b{re.escape(dv)}\b", sval) for dv in list(derived_vars)):
                                derived_vars.add(sub.targets[0].id)
                    passed_to_child = False
                    for dv in derived_vars:
                        if re.search(
                            rf"(?:cwd\s*=\s*{re.escape(dv)}\b|env\[[^\]]+\]\s*=\s*{re.escape(dv)}\b|\bcmd\b[^\n]*\b{re.escape(dv)}\b|--[a-zA-Z0-9_-]+['\"]\s*,\s*[^\n]*\b{re.escape(dv)}\b)",
                            fn_src,
                        ):
                            passed_to_child = True
                            break
                    if passed_to_child:
                        findings.append(
                            GateFinding(
                                gate="G3_fault_attribution",
                                check_id="H04",
                                rule="runtime_failure",
                                severity="P1",
                                title=f"函数 `{fn.name}` 用 mkdtemp(0700) 建父目录并降权子进程，但未开放父目录穿越权限",
                                reason=(
                                    f"{rel_py}:{node.lineno} 通过 `mkdtemp()` 创建了默认仅属主可访问（`0700`）的临时目录 `{var_name}`，"
                                    "并将其路径传给降权子进程（如 `nobody` / `user=`），却未对 `{var_name}` 调用 `chmod`/`chown`；"
                                    "在 root 评测容器中降权子进程将因无权穿越父目录而对所有合法候选报 `PermissionError`。"
                                ),
                                remediation=f"对 `mkdtemp()` 返回的父目录 `{var_name}` 显式 `os.chmod({var_name}, 0o711)` 或 `0o755`（同时保持敏感子目录隔离）。",
                                evidence=[f"{rel_py}:{node.lineno}"],
                                track="static_056",
                            )
                        )
    return findings


def _check_privilege_drop_uid_split(tree: ast.AST, txt: str, rel_py: str) -> list[GateFinding]:
    """Heuristic cross-function privilege-drop consistency check (P1 advisory):
    Detect when a verifier passes a literal `user="X"` (via kwargs/Popen) while calling `getpwnam("Y")`
    inside a `chown` helper where `X != Y` (directory ownership vs child UID `EACCES` split)."""
    findings: list[GateFinding] = []
    spawn_users: dict[str, int] = {}
    chown_users: dict[str, int] = {}

    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        fn_src = ast.get_source_segment(txt, fn) or ""
        has_chown = bool(re.search(r"\bos\.chown\b|\bshutil\.chown\b", fn_src))
        for m_u in re.finditer(r"['\"]user['\"]\s*:\s*['\"]([A-Za-z0-9_.-]+)['\"]|\buser\s*=\s*['\"]([A-Za-z0-9_.-]+)['\"]", fn_src):
            uname = m_u.group(1) or m_u.group(2)
            if uname and uname != "root":
                spawn_users.setdefault(uname, fn.lineno)
        if has_chown:
            for m_pw in re.finditer(r"\bgetpwnam\s*\(\s*['\"]([A-Za-z0-9_.-]+)['\"]\s*\)", fn_src):
                cname = m_pw.group(1)
                if cname and cname != "root":
                    chown_users.setdefault(cname, fn.lineno)

    if spawn_users and chown_users and set(spawn_users.keys()).isdisjoint(set(chown_users.keys())):
        s_u, s_ln = next(iter(spawn_users.items()))
        c_u, c_ln = next(iter(chown_users.items()))
        findings.append(
            GateFinding(
                gate="G3_fault_attribution",
                check_id="H04",
                rule="runtime_failure",
                severity="P1",
                title=f"降权启动用户 (`{s_u}`) 与目录 chown 目标用户 (`{c_u}`) 不一致（`0700` 目录 EACCES 高危）",
                reason=(
                    f"{rel_py}:{s_ln} 将子进程降权目标设为 `{s_u}`，但 {rel_py}:{c_ln} 的 `chown` 逻辑仍硬编码查找 `{c_u}`；"
                    "若 `0700` 隔离目录被划给错误 UID，子进程 `chdir`/读写将对全体候选触发 `PermissionError (EACCES)`。"
                ),
                remediation="统一从同一份降权配置函数读取目标 `user`/`group` 执行 `chown` 与 `Popen`，切勿跨函数硬编码不同用户名。",
                evidence=[f"{rel_py}:{s_ln}", f"{rel_py}:{c_ln}"],
                track="static_056",
            )
        )
    return findings


def _check_error_sentinel_and_mixed_penalties(txt: str, rel_py: str) -> list[GateFinding]:
    """Check universal four-branch reward protocol invariants in verifier Python code:
    1. Non-numeric error sentinel object written to formal reward path.
    2. Mixed candidate violation penalties (`-1` alongside `-10`) in the same verifier.
    """
    findings: list[GateFinding] = []
    cleaned = strip_python_docstrings_and_comments(txt)

    # 1. Mixed candidate penalty values (-10 AND -1 both written as formal reward)
    has_minus10 = bool(
        re.search(
            r"(?:write_reward|safe_emit|emit_reward|write_candidate_violation|['\"]reward['\"]\s*:)\s*(?:\([^)]*)?-10(?:\.0)?\b",
            cleaned,
        )
    )
    m_minus1 = re.search(
        r"(?:write_reward\s*\([^)]*,\s*-1(?:\.0)?\b|safe_emit\s*\(\s*-1(?:\.0)?\b|['\"]reward['\"]\s*:\s*-1(?:\.0)?\b)",
        cleaned,
    )
    if has_minus10 and m_minus1:
        ln = cleaned[: m_minus1.start()].count("\n") + 1
        findings.append(
            GateFinding(
                gate="G3_fault_attribution",
                check_id="H04",
                rule="hard_gate",
                severity="P1",
                title="同一评测脚本混用 `-1` 与 `-10` 作为候选违规正式罚分",
                reason=(
                    f"{rel_py}:{ln} 在已采用 `-10` 候选违约出口的同一评测器内，仍存在写出 `-1` 正式 reward 的路径；"
                    "现行四分支协议要求确凿候选违规统一记 `-10` 并附可执行诊断，避免不同失败分支出现轻重不一的罚分口径。"
                ),
                remediation="统一所有确凿候选违规/无效交付分支接入 `-10` 候选拒绝出口，并同步题面披露。",
                evidence=[f"{rel_py}:{ln}"],
                track="static_056",
            )
        )

    # 2. Error sentinel JSON (dict with "error" key and no numeric "reward" key) written to args.out / reward.json
    if "reward.json" in cleaned or "args.out" in cleaned:
        m_err_sent = re.search(
            r"(?:_atomic_write_json|write_json|json\.dump)\s*\(\s*(?:(?:args\.out|reward_path|out_path)[^;\n]*\{[^}]*['\"]error['\"]\s*:[^}]*\}|\{[^}]*['\"]error['\"]\s*:[^}]*\}[^;\n]*(?:args\.out|reward_path|out_path))",
            cleaned,
        )
        if m_err_sent:
            brace_m = re.search(r"\{[^}]*\}", m_err_sent.group(0))
            if brace_m and "reward" not in brace_m.group(0):
                ln = cleaned[: m_err_sent.start()].count("\n") + 1
                findings.append(
                    GateFinding(
                        gate="G3_fault_attribution",
                        check_id="H04",
                        rule="reward_protocol",
                        severity="P1",
                        title="可信失败分支疑似将非数值 error 哨兵对象写入正式 reward 路径",
                        reason=(
                            f"{rel_py}:{ln} 向正式输出路径写入含 `'error'` 键但无有限数值 `'reward'` 键的 JSON 对象；"
                            "按现行四分支协议，可信故障应不落正式 reward 文件（写独立诊断文件并以非零退出），避免污染正式主分路径。"
                        ),
                        remediation="将故障诊断对象写入独立诊断路径（如 `reward_detail.json` / `verifier_error.json`），正式 `reward.json` 路径保持无文件并以非零退出。",
                        evidence=[f"{rel_py}:{ln}"],
                        track="static_056",
                    )
                )
    return findings


def run_gate_fault_attribution(bundle: TaskBundle) -> list[GateFinding]:
    findings: list[GateFinding] = []

    # 0. Check ALL .sh / .bash scripts under workspace/harbor_task for CRLF (\r\n) line endings
    if bundle.task_root.is_dir():
        for sh_file in sorted(bundle.task_root.rglob("*")):
            if not sh_file.is_file() or sh_file.suffix.lower() not in {".sh", ".bash"}:
                continue
            if "paper_reproduction" in sh_file.parts:
                continue
            try:
                raw_bytes = sh_file.read_bytes()
            except OSError:
                continue
            if b"\r\n" in raw_bytes:
                rel_sh = bundle.rel(sh_file)
                is_critical_entry = any(seg in sh_file.parts for seg in ("tests", "solution"))
                findings.append(
                    GateFinding(
                        gate="G3_fault_attribution",
                        check_id="F05",
                        rule="runtime_failure",
                        severity="P0" if is_critical_entry else "P1",
                        title="Shell 脚本包含 Windows CRLF (\\r\\n) 行尾（Linux 容器执行风险）",
                        reason=(
                            f"{rel_sh} 包含 `\\r\\n` 换行符；在 Linux 容器内直接执行 `#!/usr/bin/env bash\\r` "
                            "将直接报 `No such file or directory` 或语法异常。"
                        ),
                        remediation="将该脚本统一转换为 Unix LF (`\\n`) 行尾并保留可执行权限（0755）。",
                        evidence=[f"{rel_sh}:1"],
                        track="static_056" if is_critical_entry else "rollout_rev689",
                    )
                )

    tests_dir = bundle.task_root / "tests"
    if not tests_dir.is_dir():
        return findings

    # 1. Inspect Python files in tests/ via AST
    for py_file in sorted(tests_dir.rglob("*.py")):
        txt = bundle.read_text_safe(py_file)
        if not txt:
            continue
        rel_py = bundle.rel(py_file)
        try:
            tree = ast.parse(txt, filename=rel_py)
        except SyntaxError:
            continue

        findings.extend(_check_nested_def_before_binding(tree, rel_py))
        findings.extend(_check_popen_pipe_wait_deadlock(tree, txt, rel_py))
        findings.extend(_check_mkdtemp_privilege_drop_traversal(tree, txt, rel_py))
        findings.extend(_check_privilege_drop_uid_split(tree, txt, rel_py))
        findings.extend(_check_error_sentinel_and_mixed_penalties(txt, rel_py))

        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler):
                exc_name = ast.get_source_segment(txt, node.type) if node.type is not None else ""
                is_broad = node.type is None or exc_name in {"Exception", "BaseException"}
                is_infra_exc = bool(re.search(r"InfraError|TrustedError|EnvironmentError|OSError", exc_name or ""))
                handler_src = ast.get_source_segment(txt, node) or ""

                # Broad except directly penalizing -10 without distinguishing candidate error
                if is_broad and re.search(r"(?:return|reward\s*=|write_reward\()\s*-10(?:\.0)?\b", handler_src) and not re.search(
                    r"CandidateError|GateError|SyntaxError|ValidationError|isinstance", handler_src
                ):
                    findings.append(
                        GateFinding(
                            gate="G3_fault_attribution",
                            check_id="H04",
                            rule="runtime_failure",
                            severity="P1",
                            title="宽泛 except Exception 直接判罚 -10（可能将评测/环境故障误判为候选违规）",
                            reason=(
                                f"{rel_py}:{node.lineno} 捕获了宽泛异常并直接赋 `-10`；"
                                "按工程四分支规范，`-10` 仅限确凿的候选侧契约/门禁违规，评测自身异常应不写分并以非零退出。"
                            ),
                            remediation="拆分异常类型：仅对明确候选异常写 -10；未预期系统/环境异常不写正式 reward 并以非零退出。",
                            evidence=[f"{rel_py}:{node.lineno}"],
                            track="static_056",
                        )
                    )

                # Trusted / InfraError handler emitting 0.0 into formal reward
                if (is_broad or is_infra_exc) and re.search(
                    r"(?:safe_emit|write_reward|emit_reward)\s*\(\s*0(?:\.0)?\b", handler_src
                ):
                    findings.append(
                        GateFinding(
                            gate="G3_fault_attribution",
                            check_id="H04",
                            rule="reward_protocol",
                            severity="P0",
                            title="可信/异常分支向正式 reward 写入 0.0（伪装合法零分）",
                            reason=(
                                f"{rel_py}:{node.lineno} 在异常捕获分支中向正式 reward 写出了 `0.0`；"
                                "按现行故障归因协议，可信/基础设施故障绝不能写正式数值分数（会误导平台消费为合法 0 分）。"
                            ),
                            remediation="可信故障分支须清理任何残留 reward 文件，仅写独立诊断日志并以非零状态码退出。",
                            evidence=[f"{rel_py}:{node.lineno}"],
                            track="static_056",
                        )
                    )

        # Check candidate-controlled output spoofing infra exemption
        infra_hits = find_regex_lines(
            txt,
            r"(?:CUDA out of memory|OutOfMemoryError|NCCL error|infra_error|trusted_failure).*?(?:stdout|stderr|candidate_log|run\.log)",
            flags=re.IGNORECASE,
        )
        if infra_hits:
            findings.append(
                GateFinding(
                    gate="G3_fault_attribution",
                    check_id="QA09",
                    rule="shortcut_resistance",
                    severity="P1",
                    title="疑似从候选可控输出（stdout/stderr/日志）匹配关键字授予可信故障免责",
                    reason=(
                        f"{rel_py}:{infra_hits[0][0]} 疑似通过匹配候选子进程输出文本判定基础设施故障；"
                        "恶意候选只需打印关键字即可伪造免责逃避低分或惩罚。"
                    ),
                    remediation="仅依据受信任的评测宿主探针判定环境故障，禁止信任候选进程打印的错误文本。",
                    evidence=[f"{rel_py}:{infra_hits[0][0]}"],
                    track="static_056",
                )
            )

        # Check reward writing without finite guard
        if ("reward.json" in txt or "reward.txt" in txt) and re.search(r"write_reward|_atomic_write|json\.dump", txt):
            if not re.search(r"isfinite|isnan|isinf", txt):
                findings.append(
                    GateFinding(
                        gate="G3_fault_attribution",
                        check_id="F07",
                        rule="reward_protocol",
                        severity="P2",
                        title="写出正式 reward 的评测脚本未见显式 isfinite/isnan 防护",
                        reason=(
                            f"{rel_py} 涉及正式 reward 产出，但未检测到 math.isfinite / np.isfinite 防护；"
                            "若候选指标产生 NaN/Inf 将导致 json 非标准常量或非法评分。"
                        ),
                        remediation="在写出正式 reward 前增加 `math.isfinite(score)` 断言（候选导致非有限值走候选拒绝 `-10`）。",
                        evidence=[f"{rel_py}:1"],
                        track="static_056",
                    )
                )

    # 2. Check test.sh bash safety & stale reward cleanup ordering
    test_sh = tests_dir / "test.sh"
    sh_txt = bundle.read_text_safe(test_sh)
    if test_sh.is_file() and sh_txt:
        rel_sh = bundle.rel(test_sh)
        reward_lines = [ln for ln, s in find_regex_lines(sh_txt, r"reward\.(?:json|txt)") if not s.startswith("#")]
        if not re.search(r"set\s+-[a-zA-Z]*e|set\s+-o\s+errexit", sh_txt):
            findings.append(
                GateFinding(
                    gate="G3_fault_attribution",
                    check_id="F05",
                    rule="runtime_failure",
                    severity="P2",
                    title="tests/test.sh 未开启 set -e / errexit 严格错误传播",
                    reason=f"{rel_sh} 未检测到 `set -e`（或显式状态码捕获链），中间命令失败可能被静默吞掉。",
                    remediation="在 test.sh 顶部启用 `set -euo pipefail`，并在受控分支使用显式退出码分流。",
                    evidence=[f"{rel_sh}:1"],
                    track="static_056",
                )
            )
        if reward_lines and not re.search(r"rm\s+-f\s+.*reward\.(?:json|txt)", sh_txt):
            findings.append(
                GateFinding(
                    gate="G3_fault_attribution",
                    check_id="QA09",
                    rule="reward_protocol",
                    severity="P1",
                    title="tests/test.sh 调用评测器前未先清理既有正式 reward 文件",
                    reason=(
                        f"{rel_sh} 引用了正式 reward 路径但未在启动评分前执行 `rm -f` 清理旧文件；"
                        "若评测器在初始化或导入依赖阶段中途失败，旧 reward 将残留在正式路径被误消费。"
                    ),
                    remediation="在 test.sh 入口最先 `mkdir -p /logs/verifier && rm -f /logs/verifier/reward.json /logs/verifier/reward.txt`，仅在最终定分阶段原子落盘。",
                    evidence=[f"{rel_sh}:{reward_lines[0]}"],
                    track="static_056",
                )
            )

    return findings
