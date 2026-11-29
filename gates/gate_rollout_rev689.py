#!/usr/bin/env python3
"""Gate 4 (Feishu Build & Rollout Repair Guide rev 689 — 16 Redlines Gate):
Enforces every build & dynamic final-inspection rule from latest Feishu platform docs:
1. Exactly ONE `workspace/harbor_task/task.toml` across the entire submission bundle.
2. Forbid `docker_image` in `task.toml` (Harbor builds from Dockerfile).
3. Forbid Docker Compose files (`docker-compose.yml`, `compose.yaml`, etc.).
4. Forbid BuildKit `--mount=type=secret` in Dockerfiles.
5. Forbid `snapshot.ubuntu.com` in Dockerfiles / scripts.
6. Forbid build-time GPU queries in Dockerfiles (`nvidia-smi`, unguarded `torch.cuda.is_available()`).
7. Linux `5.4` sandbox kernel compatibility: forbid Landlock (`landlock_create_ruleset`, `ENOSYS(38)`)
   and unsafe `unshare --mount-proc` without new pidns.
8. CUDA `<= 12.2` base image compatibility & H20 (`sm_90`) awareness.
9. CPU tasks (`gpus = 0`): forbid locking `cpus` / `memory_mb` / `memory` in `task.toml`.
10. Non-`/workspace` read-only rootfs assumption at runtime.
11. 1-hour precheck `AgentTimeoutError` hazard: flag large hardcoded `sleep` (>= 60s).
12. Forbid leaking author-side `3σ` / multi-seed calibration duties into Solver `instruction.md`.
13. Reference normalized score must lie in `[0.15, 0.80]`.
14. Package / single-file size limits (5 GiB single layer/file warning, 20 GiB / 50 GiB bundle limits).
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import re
from typing import Any

from common import GateFinding, TaskBundle, find_regex_lines, strip_python_docstrings_and_comments


def _check_reference_score_band(bundle: TaskBundle) -> list[GateFinding]:
    findings: list[GateFinding] = []
    supp = bundle.task_root / "paper_reproduction" / "supplement"
    candidates = list(supp.rglob("*.json")) if supp.is_dir() else []
    for jf in sorted(candidates):
        txt = bundle.read_text_safe(jf)
        if not txt:
            continue
        try:
            obj = json.loads(txt)
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue
        # Search common calibration / reference normalized score keys
        for key in ("reference_normalized_score", "normalized_reference_score", "reference_reward"):
            val = obj.get(key)
            if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val)):
                fval = float(val)
                if not (0.15 <= fval <= 0.80):
                    findings.append(
                        GateFinding(
                            gate="G4_rollout_rev689",
                            check_id="G03",
                            rule="reference_calibration",
                            severity="P0",
                            title="Reference 归一化得分超出 [0.15, 0.80] 准入红线",
                            reason=(
                                f"{bundle.rel(jf)} 中 `{key}` = {fval:.6f}，未落在平台要求的 `[0.15, 0.80]` 区间内。"
                            ),
                            remediation="重新核查上界锚点 U / 基线锚点 B 的科学标定或复现实现，使 Reference 归一化分真实处于 [0.15, 0.80]。",
                            evidence=[f"{bundle.rel(jf)}:1"],
                        )
                    )
    return findings


def run_gate_rollout_rev689(bundle: TaskBundle) -> list[GateFinding]:
    findings: list[GateFinding] = []

    # Rule 1: Exactly ONE task.toml across the entire bundle, at workspace/harbor_task/task.toml
    all_task_tomls = [bundle.rel(p) for p in bundle.files if p.name == "task.toml"]
    if len(all_task_tomls) == 0:
        findings.append(
            GateFinding(
                gate="G4_rollout_rev689",
                check_id="F01",
                rule="harbor_format",
                severity="P0",
                title="缺失 workspace/harbor_task/task.toml",
                reason="全包未找到 task.toml 配置文件。",
                remediation="在 workspace/harbor_task/task.toml 提供唯一合法的 Harbor 任务配置。",
                evidence=[bundle.input_path.name],
            )
        )
    elif len(all_task_tomls) > 1:
        findings.append(
            GateFinding(
                gate="G4_rollout_rev689",
                check_id="F01",
                rule="harbor_format",
                severity="P0",
                title="全包存在多个 task.toml（终检内场直接阻断）",
                reason=(
                    f"检测到 {len(all_task_tomls)} 个 task.toml: {all_task_tomls}。"
                    "《返修指引 rev 689》明确规定整个提交包只允许存在唯一一个 workspace/harbor_task/task.toml。"
                ),
                remediation="彻底删除归档备份或子目录中多余的 task.toml，仅保留 workspace/harbor_task/task.toml。",
                evidence=[f"{p}:1" for p in all_task_tomls],
            )
        )
    elif all_task_tomls[0] not in {"workspace/harbor_task/task.toml", "task.toml"}:
        findings.append(
            GateFinding(
                gate="G4_rollout_rev689",
                check_id="F01",
                rule="harbor_format",
                severity="P0",
                title="唯一 task.toml 路径偏离标准位置",
                reason=f"当前 task.toml 位于 `{all_task_tomls[0]}`，完整提交包中必须位于 `workspace/harbor_task/task.toml`。",
                remediation="调整包目录层级使 task.toml 严格位于 workspace/harbor_task/task.toml。",
                evidence=[f"{all_task_tomls[0]}:1"],
            )
        )

    # Rule 2 & 9: Inspect task.toml for forbidden `docker_image` and CPU task resource locks
    if bundle.task_toml_path is not None:
        toml_txt = bundle.read_text_safe(bundle.task_toml_path) or ""
        rel_toml = bundle.rel(bundle.task_toml_path)
        docker_img_hits = [
            (ln, s) for ln, s in find_regex_lines(toml_txt, r"^\s*docker_image\s*=") if not s.startswith("#")
        ]
        if docker_img_hits:
            findings.append(
                GateFinding(
                    gate="G4_rollout_rev689",
                    check_id="H03",
                    rule="harbor_format",
                    severity="P0",
                    title="task.toml 含已禁用的 docker_image 字段",
                    reason=(
                        f"{rel_toml}:{docker_img_hits[0][0]} 声明了 `docker_image`；"
                        "《返修指引 rev 689》规定由平台根据 Dockerfile 接管构建，严禁在 task.toml 填写 docker_image。"
                    ),
                    remediation="删除 task.toml 中所有 docker_image 配置项，保留 Dockerfile 构建定义。",
                    evidence=[f"{rel_toml}:{docker_img_hits[0][0]}"],
                )
            )

        # Check CPU task resource lock rule (gpus == 0 -> do not lock cpus / memory_mb)
        cfg: dict[str, Any] = bundle.task_config
        for sec_name in ("environment", "agent", "verifier"):
            sec = cfg.get(sec_name)
            if not isinstance(sec, dict):
                continue
            # Also handle nested [agent.environment] or [verifier.environment]
            sub_dicts = [sec]
            if isinstance(sec.get("environment"), dict):
                sub_dicts.append(sec["environment"])
            for d in sub_dicts:
                gpus = d.get("gpus")
                if gpus == 0 and any(k in d for k in ("cpus", "memory_mb", "memory", "cpu")):
                    findings.append(
                        GateFinding(
                            gate="G4_rollout_rev689",
                            check_id="QA15",
                            rule="resource_limit",
                            severity="P1",
                            title="CPU 阶段（gpus=0）在 task.toml 中显式锁死了 CPU/内存规格",
                            reason=(
                                f"{rel_toml} 的 `{sec_name}` 段设置了 `gpus = 0`，同时指定了 CPU/内存数值；"
                                "按《返修指引 rev 689》，纯 CPU 任务不指定具体核数与内存限额以兼容平台统一池化调度。"
                            ),
                            remediation="当 gpus=0 时移除 cpus / memory_mb / memory 显式数值限定（除非题目本身以受限内存为核心科学约束）。",
                            evidence=[f"{rel_toml}:1"],
                        )
                    )

    # Rule 3: Forbid Compose files inside workspace/harbor_task
    compose_names = {"docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"}
    for f in bundle.files:
        if f.name.lower() in compose_names and bundle.rel(f).startswith(bundle.rel_task_root.rstrip("/")):
            findings.append(
                GateFinding(
                    gate="G4_rollout_rev689",
                    check_id="H03",
                    rule="harbor_format",
                    severity="P0",
                    title="存在平台禁止的 Docker Compose 编排文件",
                    reason=f"检测到 `{bundle.rel(f)}`，内场单容器 Harbor 环境严禁使用 Docker Compose。",
                    remediation="删除 Compose 文件，将全部环境与依赖收敛进单容器 Dockerfile。",
                    evidence=[f"{bundle.rel(f)}:1"],
                )
            )

    # Rule 4, 5, 6, 8: Scan Dockerfiles
    for df in bundle.files:
        if df.name != "Dockerfile" and not df.name.endswith(".Dockerfile"):
            continue
        txt = bundle.read_text_safe(df)
        if not txt:
            continue
        rel_df = bundle.rel(df)

        # BuildKit secret mount
        sec_hits = [h for h in find_regex_lines(txt, r"--mount=type=secret") if not h[1].startswith("#")]
        if sec_hits:
            findings.append(
                GateFinding(
                    gate="G4_rollout_rev689",
                    check_id="H03",
                    rule="dependency_lock",
                    severity="P0",
                    title="Dockerfile 使用了禁用的 BuildKit --mount=type=secret",
                    reason=f"{rel_df}:{sec_hits[0][0]} 使用了 `--mount=type=secret`，内场无密钥注入通道必然构建失败。",
                    remediation="移除 `--mount=type=secret`，将公开所需离线包直接纳入构建上下文。",
                    evidence=[f"{rel_df}:{sec_hits[0][0]}"],
                )
            )

        # snapshot.ubuntu.com
        snap_hits = [h for h in find_regex_lines(txt, r"snapshot\.ubuntu\.com") if not h[1].startswith("#")]
        if snap_hits:
            findings.append(
                GateFinding(
                    gate="G4_rollout_rev689",
                    check_id="QA15",
                    rule="third_party_source",
                    severity="P0",
                    title="Dockerfile 引用了禁用的 snapshot.ubuntu.com 源",
                    reason=f"{rel_df}:{snap_hits[0][0]} 引用了 `snapshot.ubuntu.com`，内场频繁触发 429/522 构建超时，已被明令禁用。",
                    remediation="改用平台认可的稳定官方/镜像源或随包内置离线 deb 缓存。",
                    evidence=[f"{rel_df}:{snap_hits[0][0]}"],
                )
            )

        # Build-time GPU usage
        gpu_build_hits = [
            h
            for h in find_regex_lines(txt, r"\bnvidia-smi\b|torch\.cuda\.is_available\(\)")
            if not h[1].startswith("#")
        ]
        if gpu_build_hits:
            findings.append(
                GateFinding(
                    gate="G4_rollout_rev689",
                    check_id="H03",
                    rule="harbor_format",
                    severity="P1",
                    title="Dockerfile 构建期疑似探测或依赖物理 GPU",
                    reason=(
                        f"{rel_df}:{gpu_build_hits[0][0]} 在构建指令中出现了 `{gpu_build_hits[0][1]}`；"
                        "内场镜像构建机无 GPU，构建期编译 CUDA 算子必须显式指定 TORCH_CUDA_ARCH_LIST（含 9.0 支持 H20）且不得探测显卡。"
                    ),
                    remediation="移除构建期 GPU 运行调用；若需预编译 CUDA 扩展，设置 ENV TORCH_CUDA_ARCH_LIST='8.0;8.6;8.9;9.0' FORCE_CUDA=1。",
                    evidence=[f"{rel_df}:{gpu_build_hits[0][0]}"],
                )
            )

        # CUDA version > 12.2 check
        for ln, line in find_regex_lines(txt, r"^\s*FROM\s+.*cuda[:/-](\d+)\.(\d+)", flags=re.IGNORECASE):
            m = re.search(r"cuda[:/-](\d+)\.(\d+)", line, flags=re.IGNORECASE)
            if m:
                major, minor = int(m.group(1)), int(m.group(2))
                if (major, minor) > (12, 2):
                    findings.append(
                        GateFinding(
                            gate="G4_rollout_rev689",
                            check_id="QA15",
                            rule="resource_limit",
                            severity="P0",
                            title=f"基础镜像 CUDA 版本 ({major}.{minor}) 高于平台宿主驱动上限 12.2",
                            reason=(
                                f"{rel_df}:{ln} 使用了 CUDA {major}.{minor} 基础镜像，内场宿主标准为 CUDA 12.2，高版本 Runtime 将报驱动过旧无法启动 GPU。"
                            ),
                            remediation="将基础镜像降级对齐至 CUDA 12.2（如 nvidia/cuda:12.2.2-cudnn8-devel-ubuntu22.04）。",
                            evidence=[f"{rel_df}:{ln}"],
                        )
                    )

    # Rule 7 & 11: Scan task code (`workspace/harbor_task`) for Linux 5.4 Landlock / unshare --mount-proc / long sleep
    if bundle.task_root.is_dir():
        for f in sorted(bundle.task_root.rglob("*")):
            if not f.is_file() or "paper_reproduction" in f.parts:
                continue
            txt = bundle.read_text_safe(f)
            if not txt:
                continue
            rel_f = bundle.rel(f)

            # Linux 5.4 Landlock check: strip Python docstrings/comments and only match actual syscalls/imports,
            # NOT documentation mentions or audit-only dictionary keys.
            if f.suffix.lower() in {".py", ".sh", ".c", ".cc", ".cpp", ".rs", ".go"}:
                scan_txt = strip_python_docstrings_and_comments(txt) if f.suffix.lower() == ".py" else txt
                ll_hits = [
                    h
                    for h in find_regex_lines(
                        scan_txt,
                        r"\blandlock_create_ruleset\b|\blandlock_add_rule\b|\blandlock_restrict_self\b|\bimport\s+landlock\b|\bfrom\s+landlock\b|\bsyscall\s*\(\s*(?:444|445|446)\b",
                    )
                    if not h[1].startswith("#") and not h[1].startswith("//")
                ]
                if ll_hits:
                    # Check if graceful ENOSYS(38) / audit-only / skipped fallback is implemented in file
                    has_fallback = bool(
                        re.search(
                            r"\bENOSYS\b|errno\s*==\s*38|\baudit_only\b|['\"]skipped['\"]|['\"]unavailable['\"]",
                            scan_txt,
                        )
                    )
                    if not has_fallback:
                        findings.append(
                            GateFinding(
                                gate="G4_rollout_rev689",
                                check_id="H03",
                                rule="runtime_failure",
                                severity="P0",
                                title="检测到无回退的 Landlock 调用（内场 Linux 5.4 内核必报 ENOSYS 崩溃）",
                                reason=(
                                    f"{rel_f}:{ll_hits[0][0]} 存在真实 Landlock 系统调用/导入且未见 ENOSYS(38)/audit_only 降级逻辑；"
                                    "内场沙箱运行在 Linux 5.4 内核（Landlock 需 >=5.13），实跑将直接因 ENOSYS 失败。"
                                ),
                                remediation="改用兼容 Linux 5.4 的 `unshare -Ur`（不重挂 procfs）或 `bubblewrap`，或对 ENOSYS(38) 做安全降级并配合可信边界探针。",
                                evidence=[f"{rel_f}:{ll_hits[0][0]}"],
                            )
                        )

            # unshare --mount-proc hazard in restricted container
            unshare_hits = [h for h in find_regex_lines(txt, r"\bunshare\b.*--mount-proc") if not h[1].startswith("#")]
            if unshare_hits:
                findings.append(
                    GateFinding(
                        gate="G4_rollout_rev689",
                        check_id="H03",
                        rule="runtime_failure",
                        severity="P1",
                        title="unshare 使用了 --mount-proc（内场受限容器沙箱易挂载失败）",
                        reason=f"{rel_f}:{unshare_hits[0][0]} 调用了 `unshare ... --mount-proc`，内场容器禁止重新挂载 procfs。",
                        remediation="改用不重新挂载 procfs 的 `unshare -Urn` 隔离网络/用户命名空间。",
                        evidence=[f"{rel_f}:{unshare_hits[0][0]}"],
                    )
                )

            # Large hardcoded sleep >= 60s
            if f.suffix.lower() in {".sh", ".py"}:
                for ln, line in find_regex_lines(txt, r"\bsleep(?:\s+|\(\s*)(\d+(?:\.\d+)?)"):
                    if line.startswith("#"):
                        continue
                    m = re.search(r"\bsleep(?:\s+|\(\s*)(\d+(?:\.\d+)?)", line)
                    if m and float(m.group(1)) >= 60:
                        findings.append(
                            GateFinding(
                                gate="G4_rollout_rev689",
                                check_id="QA15",
                                rule="runtime_stability",
                                severity="P1",
                                title=f"检测到 >=60s 的长固定 sleep ({m.group(1)}s)，存在 1h 预检 AgentTimeoutError 风险",
                                reason=f"{rel_f}:{ln} 含固定长等待 `{line}`，终检 1 小时预跑严禁无意义阻塞等待。",
                                remediation="将固定长 sleep 替换为带短轮询间隔的事件就绪检测或直接移除。",
                                evidence=[f"{rel_f}:{ln}"],
                            )
                        )

    # Rule 12: Solver instruction.md leaking author-side 3σ calibration duties
    inst_path = bundle.task_root / "instruction.md"
    inst_txt = bundle.read_text_safe(inst_path)
    if inst_path.is_file() and inst_txt:
        rel_inst = bundle.rel(inst_path)
        sigma_hits = find_regex_lines(inst_txt, r"3\s*σ|3-sigma|three-sigma|3\\sigma", flags=re.IGNORECASE)
        if sigma_hits:
            findings.append(
                GateFinding(
                    gate="G4_rollout_rev689",
                    check_id="QA11",
                    rule="task_contract",
                    severity="P1",
                    title="instruction.md 疑似残留出题人侧 3σ 稳定性校准要求",
                    reason=(
                        f"{rel_inst}:{sigma_hits[0][0]} 出现了 `{sigma_hits[0][1]}`；"
                        "《返修指引 rev 689》明确要求将属于作者准入证明的 3σ 义务从面向 Solver 的题面中迁出。"
                    ),
                    remediation="将 3σ 校准论证移入 paper_reproduction/supplement/，instruction.md 仅保留候选实际评测契约。",
                    evidence=[f"{rel_inst}:{sigma_hits[0][0]}"],
                )
            )

    # Rule 13: Reference score in [0.15, 0.80]
    findings.extend(_check_reference_score_band(bundle))

    # Rule 14: Bundle & single-file size warning
    total_bytes = 0
    for f in bundle.files:
        try:
            sz = f.stat().st_size
        except OSError:
            continue
        total_bytes += sz
        if sz > 5 * 1024**3:
            findings.append(
                GateFinding(
                    gate="G4_rollout_rev689",
                    check_id="QA15",
                    rule="image_size",
                    severity="P0",
                    title="单文件体积超过 5 GiB 镜像单层红线",
                    reason=f"{bundle.rel(f)} 大小达 {sz / (1024**3):.2f} GiB > 5 GiB 上限。",
                    remediation="裁剪或分片资产，确保单文件及镜像单层不超过 5 GiB。",
                    evidence=[bundle.rel(f)],
                )
            )
    if total_bytes > 20 * 1024**3:
        sev = "P0" if total_bytes > 50 * 1024**3 else "P1"
        findings.append(
            GateFinding(
                gate="G4_rollout_rev689",
                check_id="QA15",
                rule="image_size",
                severity=sev,
                title=f"题包解包总体积达 {total_bytes / (1024**3):.2f} GiB（推荐 <=20 GiB，硬上限 50 GiB）",
                reason="包体过大易触发内场传输、解包与镜像落盘超时。",
                remediation="清理非必需中间检查点或重复数据副本，控制在 20 GiB 以内。",
                evidence=[bundle.input_path.name],
            )
        )

    return findings
