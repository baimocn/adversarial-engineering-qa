#!/usr/bin/env python3
"""Gate 3 (Four-Branch Fault Attribution & Anti-Cheat Gate):
Audits verifier scripts in `tests/` for real platform failure modes:
1. Broad `except:` / `except Exception:` swallowing unexpected verifier/infra faults and emitting `-10`
   (false candidate hard-gate penalty) or `0.0` with exit 0 (masking trusted failure).
2. Unsafe write order in `test.sh` / scorer: writing formal `reward.json`/`reward.txt` BEFORE risky
   post-processing that could crash and leave stale/inconsistent state.
3. Candidate-controlled log/stdout keyword matching used to grant `infra` / `trusted_failure` exemption.
4. Non-finite (`NaN`/`Inf`) score propagation or mixed `float32`/`float64` comparison without `isfinite`.
"""
from __future__ import annotations

import ast
from pathlib import Path
import re

from common import GateFinding, TaskBundle, find_regex_lines


def run_gate_fault_attribution(bundle: TaskBundle) -> list[GateFinding]:
    findings: list[GateFinding] = []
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

        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler):
                is_broad = node.type is None or (
                    isinstance(node.type, ast.Name) and node.type.id in {"Exception", "BaseException"}
                )
                if not is_broad:
                    continue
                handler_src = ast.get_source_segment(txt, node) or ""
                # Broad except directly assigning/returning -10 without re-raising or distinguishing candidate error
                if re.search(r"(?:return|reward\s*=|write_reward\()\s*-10(?:\.0)?\b", handler_src) and not re.search(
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
                                f"{rel_py}:{node.lineno} 捕获了宽泛异常 (`Exception`/`BaseException`) 并直接赋 `-10`；"
                                "按工程四分支规范，`-10` 仅限确凿的候选侧契约/门禁违规，评测自身缺库或环境 I/O 故障应归入可信故障（不写分并以非零码退出）。"
                            ),
                            remediation="拆分异常类型：仅对明确的候选格式/校验异常写 -10；未预期的系统/环境异常不写正式 reward 并以非零退出码上报。",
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
                    remediation="仅依据受信任的评测宿主探针（如评测前独立设备健康自检）判定环境故障，禁止信任候选进程打印的错误文本。",
                    evidence=[f"{rel_py}:{infra_hits[0][0]}"],
                )
            )

        # Check reward writing without finite guard
        if "reward.json" in txt or "reward.txt" in txt:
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
        # Check if set -e is missing or if risky commands appear without guard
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
        # Check if test.sh clears stale reward before scoring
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
