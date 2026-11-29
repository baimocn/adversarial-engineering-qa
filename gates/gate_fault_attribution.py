#!/usr/bin/env python3
"""Gate 3 (Four-Branch Fault Attribution & Static Runtime Safety Gate, v4.1):
Audits verifier & launch scripts for real platform failure modes mined from 165 field rejections:
1. CRLF (`\\r\\n`) line endings in `.sh` / `.bash` scripts (caused 2768 final-inspection failure!).
2. Python nested local helper `def` called BEFORE its `def` statement executes (`UnboundLocalError`,
   caused 0340-v29 `hard_gate.py:1011` vs `:1043` failure!).
3. `subprocess.Popen(..., stdout=PIPE/stderr=PIPE)` followed by `.wait()` without `.communicate()`
   (64KB pipe buffer deadlock, caused 2001-v59 failure!).
4. Broad `except Exception:` swallowing verifier/infra faults into `-10` OR emitting `0.0` on
   `InfraError`/trusted error (`safe_emit(0.0, ERROR)`, 0823-v52).
5. Candidate-controlled log/stdout keyword matching used to grant `infra` / `trusted_failure` exemption.
6. Non-finite (`NaN`/`Inf`) score propagation & `test.sh` stale reward cleanup / strict `set -e`.
"""
from __future__ import annotations

import ast
from pathlib import Path
import re

from common import GateFinding, TaskBundle, find_regex_lines


def _check_nested_def_before_binding(tree: ast.AST, rel_py: str) -> list[GateFinding]:
    """Detect direct execution of a nested function inside an enclosing function BEFORE its `def` line."""
    findings: list[GateFinding] = []

    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        nested_defs: dict[str, int] = {}
        for stmt in fn.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                nested_defs.setdefault(stmt.name, stmt.lineno)
        if not nested_defs:
            continue

        # Walk statements in fn.body that execute synchronously (skip bodies of other nested defs/classes/lambdas)
        def _visit_sync(node: ast.AST) -> None:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                return
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                cname = node.func.id
                if cname in nested_defs and node.lineno < nested_defs[cname]:
                    findings.append(
                        GateFinding(
                            gate="G3_fault_attribution",
                            check_id="F03",
                            rule="runtime_failure",
                            severity="P0",
                            title=f"Python 嵌套函数 `{cname}` 在 def 绑定前被直接调用（UnboundLocalError）",
                            reason=(
                                f"{rel_py}:{node.lineno} 在外层函数 `{fn.name}` 中同步调用了局部函数 `{cname}()`，"
                                f"但 `def {cname}` 直到第 {nested_defs[cname]} 行才执行绑定（同 0340-v29 hard_gate 实踩崩溃）。"
                            ),
                            remediation=f"将 `def {cname}` 移至首次调用（第 {node.lineno} 行）之前，或提升为模块级辅助函数。",
                            evidence=[f"{rel_py}:{node.lineno}", f"{rel_py}:{nested_defs[cname]}"],
                        )
                    )
            for child in ast.iter_child_nodes(node):
                _visit_sync(child)

        for stmt in fn.body:
            _visit_sync(stmt)

    return findings


def _check_popen_pipe_wait_deadlock(tree: ast.AST, txt: str, rel_py: str) -> list[GateFinding]:
    """Detect `p = subprocess.Popen(..., stdout=PIPE/stderr=PIPE)` followed by `p.wait()` without draining."""
    findings: list[GateFinding] = []
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        fn_src = ast.get_source_segment(txt, fn) or ""
        if "Popen" not in fn_src or "PIPE" not in fn_src or ".wait(" not in fn_src:
            continue
        if ".communicate(" in fn_src or "Thread(" in fn_src or "selectors" in fn_src or "select.select" in fn_src:
            continue
        # Confirm a Popen call actually sets stdout/stderr to PIPE inside this function
        pipe_popen_line: int | None = None
        for node in ast.walk(fn):
            if isinstance(node, ast.Call):
                call_src = ast.get_source_segment(txt, node) or ""
                if "Popen" in call_src and re.search(r"\b(?:stdout|stderr)\s*=\s*(?:subprocess\.)?PIPE\b", call_src):
                    pipe_popen_line = node.lineno
                    break
        if pipe_popen_line is not None:
            findings.append(
                GateFinding(
                    gate="G3_fault_attribution",
                    check_id="H04",
                    rule="runtime_failure",
                    severity="P1",
                    title=f"函数 `{fn.name}` 存在 Popen(PIPE) + wait() 管道缓冲区死锁隐患",
                    reason=(
                        f"{rel_py}:{pipe_popen_line} 将子进程 stdout/stderr 接到 PIPE，函数 `{fn.name}` 内调用了 `.wait()` "
                        "而未见 `.communicate()` 或异步读取线程；若合法候选输出日志超过 64KB 管道将永久阻塞超时（2001-v59 实踩案例）。"
                    ),
                    remediation="改用 `proc.communicate(timeout=...)` 或重定向至临时文件，禁止对 PIPE 子进程先 `.wait()` 后读取。",
                    evidence=[f"{rel_py}:{pipe_popen_line}"],
                )
            )
    return findings


def run_gate_fault_attribution(bundle: TaskBundle) -> list[GateFinding]:
    findings: list[GateFinding] = []

    # 0. Check ALL .sh / .bash scripts under workspace/harbor_task for CRLF (\r\n) line endings (2768 rollout killer!)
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
                is_critical_entry = any(
                    seg in sh_file.parts for seg in ("tests", "solution")
                )
                findings.append(
                    GateFinding(
                        gate="G3_fault_attribution",
                        check_id="F05",
                        rule="runtime_failure",
                        severity="P0" if is_critical_entry else "P1",
                        title="Shell 脚本包含 Windows CRLF (\\r\\n) 行尾（Linux 容器执行风险）",
                        reason=(
                            f"{rel_sh} 包含 `\\r\\n` 换行符；在 Linux 容器内直接执行 `#!/usr/bin/env bash\\r` "
                            "将直接报 `No such file or directory` 或语法异常（2768 终检曾因此直接打回）。"
                        ),
                        remediation="将该脚本统一转换为 Unix LF (`\\n`) 行尾并保留可执行权限（0755）。",
                        evidence=[f"{rel_sh}:1"],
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
                        )
                    )

                # Trusted / InfraError handler emitting 0.0 into formal reward (0823-v52 bug class!)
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
                                "按现行故障归因协议，可信/基础设施故障绝不能写正式数值分数（会误导平台消费为合法 0 分，同 0823-v52 打回案例）。"
                            ),
                            remediation="可信故障分支须清理任何残留 reward 文件，仅写独立诊断日志并以非零状态码退出。",
                            evidence=[f"{rel_py}:{node.lineno}"],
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
                        "恶意候选只需 print('CUDA out of memory') 即可伪造免责逃避低分或惩罚。"
                    ),
                    remediation="仅依据受信任的评测宿主探针判定环境故障，禁止信任候选进程打印的错误文本。",
                    evidence=[f"{rel_py}:{infra_hits[0][0]}"],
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
                    )
                )

    # 2. Check test.sh bash safety & reward write ordering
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
                )
            )
        if reward_lines and not re.search(r"rm\s+-f\s+.*reward\.(?:json|txt)", sh_txt):
            findings.append(
                GateFinding(
                    gate="G3_fault_attribution",
                    check_id="H04",
                    rule="runtime_failure",
                    severity="P2",
                    title="tests/test.sh 启动时未显式清理旧 reward 文件",
                    reason=f"{rel_sh} 在运行评测器前未执行 `rm -f /logs/verifier/reward.json`，重入调试时若中途崩溃可能残留脏分。",
                    remediation="在 test.sh 入口先创建 `/logs/verifier` 并 `rm -f` 清理任何残留正式 reward 文件，仅在最终定分阶段原子落盘。",
                    evidence=[f"{rel_sh}:{reward_lines[0]}"],
                )
            )

    return findings
