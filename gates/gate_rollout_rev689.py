#!/usr/bin/env python3
"""Gate 4 (Feishu Build & Rollout Repair Guide rev 727 + Native Harbor TaskConfig + Innerfield Sandbox Gate, v4.4):
Dual-track separation (v4.4):
- `track="static_056"`: Items that are ALSO mandatory in Official 0.5.6 static QA (`B-C01` unique task.toml,
  `G03` Reference normalized band `[0.15, 0.80]`, and `>50 GiB` total image/bundle limit).
- `track="rollout_rev689"`: Innerfield build & sandbox rollout readiness items aligned with《返修指引 rev 727》
  (CPU `5.10.135+` / H20 `5.15.152.bsk.10-amd64`), Native Harbor `TaskConfig` (`[task].name` `<org>/<name>`),
  `B-C02 docker_image`, `snapshot.ubuntu.com`, `snapshot.debian.org`, `non-amd64`, BuildKit secret, Docker Compose,
  build-time GPU, `CUDA != 12.2` & non-`cu122` wheels, DinD, Landlock `ENOSYS`, H20 `/proc` mount rejection (`unshare --mount-proc` /
  `bwrap --proc /proc` / `mount -t proc`), 2-step `unshare(CLONE_NEWUSER)` -> `uid_map/gid_map` -> `unshare(CLONE_NEWNS)`,
  shared-kernel `RLIMIT_NPROC` + common UID + unpinned BLAS threads `EAGAIN (errno=11)`, non-`/workspace` writes,
  long `sleep`, `gpus=0` CPU/RAM lock, `gpu_types` `H20` coverage, solver `3σ` hygiene, and `>5 GiB` layer size.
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
                            reason=f"{bundle.rel(jf)} 中 `{key}` = {fval:.6f}，未落在平台延续必需区间 `[0.15, 0.80]` 内。",
                            remediation="重新核查上界锚点 U / 基线锚点 B 的科学标定或复现实现，使 Reference 归一化分真实处于 [0.15, 0.80]。",
                            evidence=[f"{bundle.rel(jf)}:1"],
                            track="static_056",
                        )
                    )
    return findings


HARBOR_ORG_NAME_RX = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]*/[a-zA-Z0-9][a-zA-Z0-9._-]*$")
COMMON_SHARED_UIDS = {0, 1000, 1001, 10000, 10001, 65534}


def _check_unshare_compatibility(rel_f: str, scan_txt: str) -> list[GateFinding]:
    """Check CLI `unshare`, `bwrap`/`bubblewrap`, `mount -t proc`, and Python/C `unshare()` compatibility
    against《返修指引 rev 727》live sandbox probe matrix (CPU 5.10.135+ & H20 5.15.152.bsk.10-amd64)."""
    findings: list[GateFinding] = []
    has_fallback = bool(
        re.search(r"\bEPERM\b|\bEACCES\b|\bfallback\b|audit_only|skipped", scan_txt, re.IGNORECASE)
    )

    # 1. CLI `unshare` flags
    for ln, line in find_regex_lines(scan_txt, r"(?<![A-Za-z0-9_.\"])unshare\b(?!\s*\()"):
        if line.startswith("#") or line.startswith("//"):
            continue
        if "--mount-proc" in line:
            findings.append(
                GateFinding(
                    gate="G4_rollout_rev689",
                    check_id="H03",
                    rule="runtime_failure",
                    severity="P1" if has_fallback else "P0",
                    title="unshare 使用了 --mount-proc（内场沙箱拒绝新挂载 procfs）",
                    reason=(
                        f"{rel_f}:{ln} 调用了 `unshare ... --mount-proc`；"
                        "《返修指引 rev 727》执行 #1 实测新 PID namespace 可以创建，但新 procfs 挂载被内场沙箱拒绝。"
                    ),
                    remediation="移除 `--mount-proc`，改用不挂载新 `/proc` 的 `unshare -Ur` 或 `bubblewrap`。",
                    evidence=[f"{rel_f}:{ln}"],
                    track="rollout_rev689",
                )
            )
            continue

        after = line.split("unshare", 1)[1]
        short_flags = "".join(re.findall(r"(?:^|[\s,'\"])-([A-Za-z]+)", after))
        long_flags = set(re.findall(r"--[a-z-]+", after))
        needs_user_ns = any(ch in short_flags for ch in "mpniuCT") or bool(
            long_flags & {"--mount", "--pid", "--net", "--ipc", "--uts", "--cgroup", "--time"}
        )
        has_user_ns = ("U" in short_flags) or ("--user" in long_flags)
        if needs_user_ns and not has_user_ns:
            bwrap_fb = has_fallback or bool(re.search(r"\bbwrap\b|bubblewrap", scan_txt))
            findings.append(
                GateFinding(
                    gate="G4_rollout_rev689",
                    check_id="H03",
                    rule="runtime_failure",
                    severity="P1" if bwrap_fb else "P0",
                    title="unshare 单独创建受限命名空间未配合 -U/-Ur（内场实测必报 EPERM）",
                    reason=(
                        f"{rel_f}:{ln} 调用了 `{line}`，但未启用 `-U`/`-Ur`（user namespace）；"
                        "《返修指引 rev 727》实测表确认在 CPU 与 H20 沙箱中不先建 user namespace 直接建挂载/PID/网络等命名空间均返回 `EPERM`。"
                    ),
                    remediation="在 unshare 参数中加入 `-Ur`（或改用不挂新 `/proc` 的 `bubblewrap`）。",
                    evidence=[f"{rel_f}:{ln}"],
                    track="rollout_rev689",
                )
            )

    # 2. `bwrap` / `bubblewrap` mounting a new `/proc` (`--proc /proc`) -> H20 sandbox rejects! (`rev 727` probe table)
    bwrap_proc_hits = [
        h
        for h in find_regex_lines(scan_txt, r"(?:\bbwrap\b|bubblewrap)[^\n]*--proc\b|--proc\s+['\"]?/proc\b")
        if not h[1].startswith("#") and not h[1].startswith("//")
    ]
    if bwrap_proc_hits and re.search(r"\bbwrap\b|bubblewrap", scan_txt):
        findings.append(
            GateFinding(
                gate="G4_rollout_rev689",
                check_id="H03",
                rule="runtime_failure",
                severity="P1" if has_fallback else "P0",
                title="bubblewrap (bwrap) 挂载了新 /proc（H20 沙箱实测在挂载 /proc 时被拒绝）",
                reason=(
                    f"{rel_f}:{bwrap_proc_hits[0][0]} 在 `bwrap` 参数中使用了 `--proc /proc`；"
                    "《返修指引 rev 727》H20 (`5.15.152.bsk.10-amd64`) 探针实测确认：bubblewrap 创建命名空间并新挂载 `/proc` 在 H20 沙箱被拒绝，"
                    "不挂载新 `/proc` 的文件隔离方案方可成功通过。"
                ),
                remediation="从 `bwrap` 调用中移除 `--proc /proc`（如需只读绑定宿主 `/proc` 仅在允许时用 `--ro-bind /proc /proc` 或完全不挂新 `/proc`）。",
                evidence=[f"{rel_f}:{bwrap_proc_hits[0][0]}"],
                track="rollout_rev689",
            )
        )

    # 3. Shell / Python / C mounting a new `procfs` (`mount -t proc` or `mount(..., "proc", ...)`)
    proc_mount_hits = [
        h
        for h in find_regex_lines(
            scan_txt,
            r"\bmount\s+-t\s+proc\b|\bmount\s*\([^)\n]*['\"]proc['\"]\s*,\s*['\"]/proc\b",
        )
        if not h[1].startswith("#") and not h[1].startswith("//")
    ]
    if proc_mount_hits:
        findings.append(
            GateFinding(
                gate="G4_rollout_rev689",
                check_id="H03",
                rule="runtime_failure",
                severity="P1" if has_fallback else "P0",
                title="检测到显式挂载新 procfs（H20 与内场沙箱拒绝新挂载 /proc）",
                reason=(
                    f"{rel_f}:{proc_mount_hits[0][0]} 尝试挂载新 `proc` 文件系统 (`{proc_mount_hits[0][1]}`)；"
                    "《返修指引 rev 727》明确指出新 procfs 挂载在 H20 沙箱会被拒绝。"
                ),
                remediation="移除新挂载 `procfs` 操作，仅使用私有 `tmpfs` + `bind mount` + 只读 `remount` 实现文件隔离。",
                evidence=[f"{rel_f}:{proc_mount_hits[0][0]}"],
                track="rollout_rev689",
            )
        )

    # 4. Python/C `unshare(...)` syscall without `CLONE_NEWUSER` or single-call `CLONE_NEWUSER | CLONE_NEWNS` without uid_map
    syscall_unshare_hits = [
        h
        for h in find_regex_lines(scan_txt, r"(?:os\.unshare|\.unshare|(?<!def\s)\bunshare)\s*\([^)]*CLONE_NEW")
        if not h[1].startswith("#") and not h[1].startswith("//")
    ]
    if syscall_unshare_hits:
        has_newuser_anywhere = bool(re.search(r"CLONE_NEWUSER|0x10000000", scan_txt))
        has_uid_map = bool(re.search(r"/proc/self/uid_map|uid_map", scan_txt))
        if not has_newuser_anywhere:
            findings.append(
                GateFinding(
                    gate="G4_rollout_rev689",
                    check_id="H03",
                    rule="runtime_failure",
                    severity="P1" if has_fallback else "P0",
                    title="系统调用 unshare() 创建命名空间但未先创建 CLONE_NEWUSER（内场必报 EPERM）",
                    reason=(
                        f"{rel_f}:{syscall_unshare_hits[0][0]} 调用了 `unshare(...)` 但未见 `CLONE_NEWUSER`；"
                        "《返修指引 rev 727》实测直接创建挂载等命名空间在 CPU 与 H20 沙箱均返回 `EPERM`。"
                    ),
                    remediation="采用两步法：① `unshare(CLONE_NEWUSER)`；② 写 `/proc/self/setgroups` (`deny`)、`uid_map`、`gid_map`；③ 再 `unshare(CLONE_NEWNS)`。",
                    evidence=[f"{rel_f}:{syscall_unshare_hits[0][0]}"],
                    track="rollout_rev689",
                )
            )
        else:
            combined_single = [
                h for h in syscall_unshare_hits if "CLONE_NEWUSER" in h[1] and "CLONE_NEWNS" in h[1]
            ]
            if combined_single or not has_uid_map:
                ln_hit = combined_single[0][0] if combined_single else syscall_unshare_hits[0][0]
                findings.append(
                    GateFinding(
                        gate="G4_rollout_rev689",
                        check_id="H03",
                        rule="runtime_failure",
                        severity="P1",
                        title="系统调用 unshare() 未按两步法先写 uid_map/gid_map 再创建挂载命名空间",
                        reason=(
                            f"{rel_f}:{ln_hit} 在单次调用中合并了 `CLONE_NEWUSER | CLONE_NEWNS` 或未写入 `/proc/self/uid_map`；"
                            "《返修指引 rev 727》探针验证要求：先创建 user namespace 并完成 UID/GID 映射后，再创建 mount namespace 执行私有 tmpfs/bind/只读 remount。"
                        ),
                        remediation="拆分为两步：① `unshare(CLONE_NEWUSER)` -> 写 `setgroups`/`uid_map`/`gid_map`；② `unshare(CLONE_NEWNS)`。",
                        evidence=[f"{rel_f}:{ln_hit}"],
                        track="rollout_rev689",
                    )
                )

    return findings


def _check_rlimit_nproc_shared_uid_hazard(rel_f: str, scan_txt: str) -> list[GateFinding]:
    """Universal shared-kernel container `RLIMIT_NPROC` + common UID + unpinned thread-pool hazard detector:
    In containers sharing the host kernel without an isolated user namespace (`CLONE_NEWUSER`), Linux counts
    `RLIMIT_NPROC` tasks (processes + OS threads) per real UID across the ENTIRE host machine!
    1. Setting a tiny `RLIMIT_NPROC` (`<= 64`, e.g. `1`) in parent/`preexec_fn` before `exec` or on a shared UID
       (`1000`, `10000`, `10001`, `65534`/`nobody`), or without pinning OpenMP/BLAS threads to `1`, deterministically
       triggers `BlockingIOError: [Errno 11]` (`EAGAIN`) on multi-tenant high-core hosts (`P0`).
    2. Setting moderate `RLIMIT_NPROC` alongside generic UID (`nobody`/`65534`/`1000`/`10000`/`10001`) without
       `CLONE_NEWUSER` or without `OMP_NUM_THREADS=1` / `OPENBLAS_NUM_THREADS=1` / `MKL_NUM_THREADS=1` risks
       host-wide cross-container UID exhaustion (`P1`)."""
    findings: list[GateFinding] = []
    nproc_hits = [
        h
        for h in find_regex_lines(scan_txt, r"\bRLIMIT_NPROC\b|\bulimit\s+-u\b")
        if not h[1].startswith("#") and not h[1].startswith("//")
    ]
    has_isolated_userns = bool(re.search(r"CLONE_NEWUSER|unshare\s+-[A-Za-z]*U|\bbwrap\b|bubblewrap", scan_txt))
    used_uids = {int(u) for u in re.findall(r"(?:setresuid|setuid|uid\s*=)\s*\(?\s*(\d+)\b", scan_txt)}
    uses_nobody_name = bool(re.search(r"getpwnam\s*\(\s*['\"]nobody['\"]|user\s*=\s*['\"]nobody['\"]", scan_txt))
    uses_common_uid = bool(used_uids & COMMON_SHARED_UIDS) or uses_nobody_name
    pins_blas_threads = all(
        re.search(rf"{var}['\"\]]*\s*[:=,]\s*['\"]?\d+\b", scan_txt)
        for var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS")
    )

    if not nproc_hits:
        # Even without explicit RLIMIT_NPROC in task code, platform host limits + shared generic UID without BLAS caps can hit EAGAIN
        if "tests/" in rel_f and uses_common_uid and not has_isolated_userns and not pins_blas_threads:
            uid_hit = find_regex_lines(scan_txt, r"getpwnam\s*\(\s*['\"]nobody['\"]|user\s*=\s*['\"]nobody['\"]|(?:setresuid|setuid|uid\s*=)\s*\(?\s*(?:1000|1001|10000|10001|65534)\b")
            ln_u = uid_hit[0][0] if uid_hit else 1
            findings.append(
                GateFinding(
                    gate="G4_rollout_rev689",
                    check_id="H04",
                    rule="runtime_failure",
                    severity="P1",
                    title="评测子进程使用通用共享 UID（如 nobody/1000）且未限制 OMP/OPENBLAS/MKL 线程数（终检并发隐患）",
                    reason=(
                        f"{rel_f}:{ln_u} 在无独立 `CLONE_NEWUSER` 时使用通用共享 UID 且未设置 `OMP/OPENBLAS/MKL_NUM_THREADS`；"
                        "若宿主机对共享 UID 施加 `RLIMIT_NPROC`，128 核默认线程池易跨容器耗尽配额触发 `Errno 11 (EAGAIN)`。"
                    ),
                    remediation="建议换用题目专用高位 UID（同步 `tests/Dockerfile` `useradd -u`）并显式限制 `OMP_NUM_THREADS`/`OPENBLAS_NUM_THREADS`/`MKL_NUM_THREADS`。",
                    evidence=[f"{rel_f}:{ln_u}"],
                    track="rollout_rev689",
                )
            )
        return findings

    ln0, line0 = nproc_hits[0]

    # Extract numeric soft limit if statically visible
    soft_limit: int | None = None
    m_py = re.search(r"RLIMIT_NPROC\s*,\s*[\(\[]\s*(\d+)\b", scan_txt)
    if m_py:
        soft_limit = int(m_py.group(1))
    else:
        m_sh = re.search(r"\bulimit\s+-u\s+(\d+)\b", scan_txt)
        if m_sh:
            soft_limit = int(m_sh.group(1))

    # Check if a common/generic non-isolated UID is used (`1000`, `1001`, `10000`, `10001`, `65534`, `nobody`)
    used_uids = {int(u) for u in re.findall(r"(?:setresuid|setuid|uid\s*=)\s*\(?\s*(\d+)\b", scan_txt)}
    uses_nobody_name = bool(re.search(r"getpwnam\s*\(\s*['\"]nobody['\"]|user\s*=\s*['\"]nobody['\"]", scan_txt))
    uses_common_uid = bool(used_uids & COMMON_SHARED_UIDS) or uses_nobody_name

    # Check if set in parent / preexec_fn before child Python startup
    in_parent_or_preexec = bool(
        re.search(r"\bpreexec_fn\b", scan_txt)
        or (re.search(r"\b(?:Popen|execv[ep]?|subprocess\.run)\b", scan_txt) and "RLIMIT_NPROC" in scan_txt)
    )

    # Check whether OpenMP / OpenBLAS / MKL thread counts are explicitly pinned to 1 (shell, dict, subscript, or setdefault)
    pins_blas_threads = all(
        re.search(rf"{var}['\"\]]*\s*[:=,]\s*['\"]?1\b", scan_txt)
        for var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS")
    )

    is_tiny_limit = soft_limit is not None and soft_limit <= 64
    if is_tiny_limit and (in_parent_or_preexec or (uses_common_uid and not has_isolated_userns) or not pins_blas_threads):
        findings.append(
            GateFinding(
                gate="G4_rollout_rev689",
                check_id="H04",
                rule="runtime_failure",
                severity="P0",
                title=(
                    f"检测到极低进程/线程数上限 RLIMIT_NPROC={soft_limit} 叠加宿主机共享 UID 或父进程预置 "
                    "(终检必现 `BlockingIOError: [Errno 11]` 无分风险)"
                ),
                reason=(
                    f"{rel_f}:{ln0} 将 `RLIMIT_NPROC`/`ulimit -u` 设为 `{soft_limit}`"
                    + ("，且在父进程/`preexec_fn` 启动子进程前设置" if in_parent_or_preexec else "")
                    + ("，并使用通用 UID 在无独立 userns 的宿主机间共享进程计数" if (uses_common_uid and not has_isolated_userns) else "")
                    + ("，且未完整钉死 OMP/OPENBLAS/MKL 单线程环境变量" if not pins_blas_threads else "")
                    + "。内场多核宿主容器在共享用户空间下按整机统计同一 UID 的全部进程与线程数，触顶后子进程启动或导入 numpy/torch 即抛 `Errno 11 (EAGAIN)` 导致正式评分缺失。"
                ),
                remediation=(
                    "① 若无 `CLONE_NEWUSER`，将降权候选用户改为题目专用高 UID（同步 `tests/Dockerfile` 的 `useradd -u`），避免与宿主机 `1000/10001/65534` 撞号；"
                    "② 删除父进程/`preexec_fn` 中的 `RLIMIT_NPROC`，改由候选进程启动成功后、加载候选代码前自行调用（并预留合理线程余量）；"
                    "③ 在导入 `numpy`/`scipy`/`torch` 之前显式设置 `OMP_NUM_THREADS=1`、`OPENBLAS_NUM_THREADS=1`、`MKL_NUM_THREADS=1`。"
                ),
                evidence=[f"{rel_f}:{ln0}"],
                track="rollout_rev689",
            )
        )
    elif (uses_common_uid and not has_isolated_userns) or not pins_blas_threads:
        lim_desc = str(soft_limit) if soft_limit is not None else "动态值"
        findings.append(
            GateFinding(
                gate="G4_rollout_rev689",
                check_id="H04",
                rule="runtime_failure",
                severity="P1",
                title=f"检测到 RLIMIT_NPROC ({lim_desc}) 配合通用共享 UID 或未锁定 BLAS 线程池（终检并发 EAGAIN 隐患）",
                reason=(
                    f"{rel_f}:{ln0} 设置了 `RLIMIT_NPROC` ({lim_desc})"
                    + ("，并在无独立 userns 时切换到通用 UID（如 `nobody`/`65534`/`10001`）按整台宿主机共享计数" if (uses_common_uid and not has_isolated_userns) else "")
                    + ("，且未同时将 `OMP_NUM_THREADS`/`OPENBLAS_NUM_THREADS`/`MKL_NUM_THREADS` 限制为 `1`（128 核宿主机默认拉起大量线程计入 NPROC）" if not pins_blas_threads else "")
                    + "，高并发终检时易触发 `BlockingIOError: [Errno 11]`。"
                ),
                remediation=(
                    "改用 `CLONE_NEWUSER` 隔离用户空间或换用题目专用高 UID，将 `OMP_NUM_THREADS=1`、`OPENBLAS_NUM_THREADS=1`、`MKL_NUM_THREADS=1` 置于科学计算库导入前，"
                    "并避免在 `preexec_fn`/父进程中过早收紧 `RLIMIT_NPROC`。"
                ),
                evidence=[f"{rel_f}:{ln0}"],
                track="rollout_rev689",
            )
        )

    return findings


def run_gate_rollout_rev689(bundle: TaskBundle) -> list[GateFinding]:
    findings: list[GateFinding] = []

    # Rule 1 (B-C01 / Case 6): Exactly ONE task.toml across the entire bundle -> static_056
    all_task_tomls = [bundle.rel(p) for p in bundle.files if p.name == "task.toml"]
    if len(all_task_tomls) == 0:
        findings.append(
            GateFinding(
                gate="G4_rollout_rev689",
                check_id="B-C01",
                rule="harbor_format",
                severity="P0",
                title="缺失 workspace/harbor_task/task.toml（违反 B-C01）",
                reason="全包未找到 task.toml 配置文件。",
                remediation="在 workspace/harbor_task/task.toml 提供唯一合法的 Harbor 任务配置。",
                evidence=[bundle.input_path.name],
                track="static_056",
            )
        )
    elif len(all_task_tomls) > 1:
        findings.append(
            GateFinding(
                gate="G4_rollout_rev689",
                check_id="B-C01",
                rule="harbor_format",
                severity="P0",
                title="全包存在多个 task.toml（违反 B-C01 / Case 6，内场必拒）",
                reason=(
                    f"检测到 {len(all_task_tomls)} 个 task.toml: {all_task_tomls}。"
                    "官方 B-C01 与《返修指引 rev 689》明确规定全包只允许唯一一份 workspace/harbor_task/task.toml。"
                ),
                remediation="彻底删除归档备份或子目录中多余的 task.toml，仅保留 workspace/harbor_task/task.toml。",
                evidence=[f"{p}:1" for p in all_task_tomls],
                track="static_056",
            )
        )
    elif all_task_tomls[0] not in {"workspace/harbor_task/task.toml", "task.toml"}:
        findings.append(
            GateFinding(
                gate="G4_rollout_rev689",
                check_id="B-C01",
                rule="harbor_format",
                severity="P0",
                title="唯一 task.toml 路径偏离标准位置（违反 B-C01）",
                reason=f"当前 task.toml 位于 `{all_task_tomls[0]}`，完整提交包中必须位于 `workspace/harbor_task/task.toml`。",
                remediation="调整包目录层级使 task.toml 严格位于 workspace/harbor_task/task.toml。",
                evidence=[f"{all_task_tomls[0]}:1"],
                track="static_056",
            )
        )

    # Rule 2 (B-C02), Exec #2 (gpu_types / H20), Exec #6 (CPU gpus=0 resource lock) -> rollout_rev689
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
                    check_id="B-C02",
                    rule="harbor_format",
                    severity="P0",
                    title="task.toml 含已禁用的 docker_image 字段（违反 B-C02）",
                    reason=(
                        f"{rel_toml}:{docker_img_hits[0][0]} 声明了 `docker_image`；"
                        "官方 B-C02 与《返修指引 rev 689》明确禁止在源包 task.toml 配置 docker_image，内网访问 docker.io 会报 Network is unreachable。"
                    ),
                    remediation="删除 task.toml 中所有 docker_image 配置项，以 workspace/harbor_task/environment/Dockerfile 为准。",
                    evidence=[f"{rel_toml}:{docker_img_hits[0][0]}"],
                    track="rollout_rev689",
                )
            )

        cfg: dict[str, Any] = bundle.task_config

        # Native Harbor `TaskConfig` (`PackageInfo.name`): when `[task]` table exists, `name` is required & must match `<org>/<name>`
        task_tbl = cfg.get("task")
        if isinstance(task_tbl, dict):
            raw_tname = task_tbl.get("name")
            if not isinstance(raw_tname, str) or not raw_tname.strip():
                findings.append(
                    GateFinding(
                        gate="G4_rollout_rev689",
                        check_id="B-C01",
                        rule="harbor_format",
                        severity="P0",
                        title="task.toml 的 [task] 表缺失原生 Harbor 必填的 name 字段（prepare 阶段必败）",
                        reason=(
                            f"{rel_toml} 定义了 `[task]` 表但未填写 `name`；原生 Harbor `TaskConfig` 校验会直接抛 "
                            "`task.name Field required` 并拒绝提交镜像构建（真实终检阻断案例）。"
                        ),
                        remediation=f"在 {rel_toml} 的 `[task]` 下补齐 `<org>/<name>` 格式的 `name`（例如 `autoresearch/task_id`）。",
                        evidence=[f"{rel_toml}:1"],
                        track="rollout_rev689",
                    )
                )
            elif not HARBOR_ORG_NAME_RX.match(raw_tname.strip()):
                findings.append(
                    GateFinding(
                        gate="G4_rollout_rev689",
                        check_id="B-C01",
                        rule="harbor_format",
                        severity="P0",
                        title=f"task.toml 的 [task].name={raw_tname!r} 缺少 `<org>/` 组织名前缀（Harbor prepare 必败）",
                        reason=(
                            f"{rel_toml} 中 `[task].name` 不符合原生 Harbor `TaskConfig` 要求的 `<org>/<name>` 格式，"
                            "准备阶段配置解析将直接报错退出（真实终检阻断案例）。"
                        ),
                        remediation=f"将 `[task].name` 改为合法唯一的 `<org>/<name>`（例如 `autoresearch/{raw_tname.strip()}`）。",
                        evidence=[f"{rel_toml}:1"],
                        track="rollout_rev689",
                    )
                )

        for sec_name in ("environment", "agent", "verifier"):
            sec = cfg.get(sec_name)
            if not isinstance(sec, dict):
                continue
            sub_dicts = [sec]
            if isinstance(sec.get("environment"), dict):
                sub_dicts.append(sec["environment"])
            for d in sub_dicts:
                if any(k in d for k in ("cpus", "memory_mb", "memory", "cpu")):
                    findings.append(
                        GateFinding(
                            gate="G4_rollout_rev689",
                            check_id="QA15",
                            rule="resource_limit",
                            severity="P1",
                            title=f"task.toml `{sec_name}` 显式指定了 CPU/内存规格（违反 rev 819 执行 #6 默认池建议）",
                            reason=(
                                f"{rel_toml} 的 `{sec_name}` 段显式写了 `cpus`/`memory_mb`；"
                                "《返修指引 rev 819》执行 #6 要求不要写 CPU/内存相关配置，由平台统一默认分配（32核 & 64GB）。"
                            ),
                            remediation="移除 task.toml 环境段中的 cpus / memory_mb 字段，改用平台默认分配。",
                            evidence=[f"{rel_toml}:1"],
                            track="rollout_rev689",
                        )
                    )
                gpu_types = d.get("gpu_types")
                if isinstance(gpu_types, list) and gpu_types:
                    norm_types = {str(g).upper() for g in gpu_types}
                    if not any("H20" in g for g in norm_types):
                        findings.append(
                            GateFinding(
                                gate="G4_rollout_rev689",
                                check_id="H03",
                                rule="resource_limit",
                                severity="P1",
                                title=f"task.toml `{sec_name}` 的 gpu_types={gpu_types} 未包含 H20（内场卡型不兼容高危）",
                                reason=(
                                    f"{rel_toml} 显式限制了 `gpu_types = {gpu_types}` 且未涵盖 H20；"
                                    "《返修指引 rev 727》执行 #2 明确提示务必兼容 H20，其余卡型兼容性无法保证。"
                                ),
                                remediation='按《返修指引 rev 727》改为 `gpu_types = ["H20", "<实际使用卡型>"]`（若无实际卡型证据要求也可省略 `gpu_types`）。',
                                evidence=[f"{rel_toml}:1"],
                                track="rollout_rev689",
                            )
                        )

    # Rule 3 (Build #9 + ICM): Docker Compose -> rollout_rev689 P1
    compose_names = {"docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"}
    for f in bundle.files:
        rel_item = bundle.rel(f)
        if f.name == ".dockerignore" and rel_item.startswith(bundle.rel_task_root.rstrip("/")):
            mode = bundle.file_modes.get(rel_item)
            if mode is not None and (mode & 0o600) != 0o600:
                findings.append(
                    GateFinding(
                        gate="G4_rollout_rev689",
                        check_id="H03",
                        rule="harbor_format",
                        severity="P0",
                        title=f".dockerignore 文件权限异常 (`0o{mode:03o}`)，内场构建准备阶段必败（违反 rev 819 构建 #10）",
                        reason=(
                            f"`{rel_item}` 当前权限位为 `0o{mode:03o}`（缺少属主读写权限，如只读 `0444`）；"
                            "《返修指引 rev 819》构建 #10 明确指出 `.dockerignore` 需保持标准 `0644`，`0444` 等异常权限会在构建准备阶段直接失败。"
                        ),
                        remediation=f"将 `{rel_item}` 权限修改为 `0644`（`chmod 0644`）并确保打包时保留标准权限位。",
                        evidence=[f"{rel_item}:1"],
                        track="rollout_rev689",
                    )
                )
        if f.name.lower() in compose_names and rel_item.startswith(bundle.rel_task_root.rstrip("/")):
            findings.append(
                GateFinding(
                    gate="G4_rollout_rev689",
                    check_id="H03",
                    rule="harbor_format",
                    severity="P1",
                    title="存在 Docker Compose 编排文件（默认单容器链路不支持，须走单独评审）",
                    reason=(
                        f"检测到 `{bundle.rel(f)}`。《返修指引 rev 689》默认链路不支持多容器部署，"
                        "但《ICM 兼容性说明》强调依赖多服务的题包须单独评审，不得删服务强行适配改变题目语义。"
                    ),
                    remediation="若该 Compose 仅为无用残留可删除；若题目确实依赖多服务，请保留并向平台发起单独评审（切勿强删服务）。",
                    evidence=[f"{bundle.rel(f)}:1"],
                    track="rollout_rev689",
                )
            )

    # Scan Dockerfiles -> rollout_rev689
    for df in bundle.files:
        if df.name != "Dockerfile" and not df.name.endswith(".Dockerfile"):
            continue
        txt = bundle.read_text_safe(df)
        if not txt:
            continue
        rel_df = bundle.rel(df)

        non_amd64 = [
            h
            for h in find_regex_lines(txt, r"^\s*FROM\s+.*--platform=(?!linux/amd64\b)[^\s]+", flags=re.IGNORECASE)
            if not h[1].startswith("#")
        ]
        if non_amd64:
            findings.append(
                GateFinding(
                    gate="G4_rollout_rev689",
                    check_id="H03",
                    rule="harbor_format",
                    severity="P0",
                    title="Dockerfile 显式声明了非 linux/amd64 目标架构（ICM 构建架构不兼容）",
                    reason=f"{rel_df}:{non_amd64[0][0]} 指定了 `{non_amd64[0][1]}`，ICM 已核验目标架构固定为 `linux/amd64` (x86_64)。",
                    remediation="改为 `linux/amd64`（或移除非 amd64 `--platform` 限定）并确保二进制/wheel 为 x86_64。",
                    evidence=[f"{rel_df}:{non_amd64[0][0]}"],
                    track="rollout_rev689",
                )
            )

        sec_hits = [h for h in find_regex_lines(txt, r"--mount=type=secret") if not h[1].startswith("#")]
        if sec_hits:
            findings.append(
                GateFinding(
                    gate="G4_rollout_rev689",
                    check_id="H03",
                    rule="dependency_lock",
                    severity="P1",
                    title="Dockerfile 使用了 BuildKit --mount=type=secret（未向平台申报将报 not found）",
                    reason=(
                        f"{rel_df}:{sec_hits[0][0]} 使用了 `--mount=type=secret`；"
                        "《返修指引 rev 689》Case 1 与 ICM 说明内场默认不注入自定义 secret，除非提前向平台申请配置，否则构建失败。"
                    ),
                    remediation="先评估密钥是否必要，强烈建议转为离线依赖包；若确需密钥，须提前向平台申报名称与用途。",
                    evidence=[f"{rel_df}:{sec_hits[0][0]}"],
                    track="rollout_rev689",
                )
            )

        snap_ubuntu = [h for h in find_regex_lines(txt, r"snapshot\.ubuntu\.com") if not h[1].startswith("#")]
        if snap_ubuntu:
            findings.append(
                GateFinding(
                    gate="G4_rollout_rev689",
                    check_id="QA15",
                    rule="third_party_source",
                    severity="P0",
                    title="Dockerfile 引用了平台明令禁止的 snapshot.ubuntu.com 源",
                    reason=f"{rel_df}:{snap_ubuntu[0][0]} 引用了 `snapshot.ubuntu.com`，《返修指引 rev 689》与 ICM 均明确禁止使用 Ubuntu 时间戳快照。",
                    remediation="改为随包离线 deb 仓库（含原 InRelease 签名索引）或官方发行版固定源。",
                    evidence=[f"{rel_df}:{snap_ubuntu[0][0]}"],
                    track="rollout_rev689",
                )
            )

        snap_debian = [h for h in find_regex_lines(txt, r"snapshot\.debian\.org") if not h[1].startswith("#")]
        if snap_debian:
            findings.append(
                GateFinding(
                    gate="G4_rollout_rev689",
                    check_id="QA15",
                    rule="dependency_lock",
                    severity="P1",
                    title="Dockerfile 引用了 snapshot.debian.org（内场外网偶发 404/522 波动风险）",
                    reason=f"{rel_df}:{snap_debian[0][0]} 引用了 `snapshot.debian.org`；虽未被明文禁止，但内场构建曾出现拉取超时或 404。",
                    remediation="若内场构建遇到 404/522，请参考 rev 689 Case 4 转为随包离线 `file:` deb 仓库。",
                    evidence=[f"{rel_df}:{snap_debian[0][0]}"],
                    track="rollout_rev689",
                )
            )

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
                        f"{rel_df}:{gpu_build_hits[0][0]} 出现 `{gpu_build_hits[0][1]}`；"
                        "ICM 构建机默认无物理 GPU，构建期编译 CUDA 算子不得依赖可见 GPU（应显式设 TORCH_CUDA_ARCH_LIST）。"
                    ),
                    remediation="移除构建期物理 GPU 运行探测；如编译 CUDA 扩展，设置 ENV TORCH_CUDA_ARCH_LIST='8.0;8.6;8.9;9.0' FORCE_CUDA=1。",
                    evidence=[f"{rel_df}:{gpu_build_hits[0][0]}"],
                    track="rollout_rev689",
                )
            )

        for ln, line in find_regex_lines(txt, r"^\s*FROM\s+.*cuda[:/-](\d+)\.(\d+)", flags=re.IGNORECASE):
            m = re.search(r"cuda[:/-](\d+)\.(\d+)", line, flags=re.IGNORECASE)
            if m:
                major, minor = int(m.group(1)), int(m.group(2))
                if (major, minor) != (12, 2):
                    findings.append(
                        GateFinding(
                            gate="G4_rollout_rev689",
                            check_id="QA15",
                            rule="resource_limit",
                            severity="P1",
                            title=f"基础镜像 CUDA 版本 ({major}.{minor}) 非内场推荐的 12.2（无法保证内部兼容性）",
                            reason=(
                                f"{rel_df}:{ln} 使用了 CUDA {major}.{minor} 基础镜像；"
                                "《返修指引 rev 689》执行 #3 指出内场只能保证 CUDA 12.2 版本兼容，其他版本（过高或过低）无法保证内部兼容性。"
                            ),
                            remediation="如无强绑定依赖，建议对齐 CUDA 12.2 基础镜像（如 nvidia/cuda:12.2.2-cudnn8-devel-ubuntu22.04）。",
                            evidence=[f"{rel_df}:{ln}"],
                            track="rollout_rev689",
                        )
                    )

        cu_wheel_hits = [
            h
            for h in find_regex_lines(txt, r"download\.pytorch\.org/whl/cu(?!122\b)\d{3}|[+-]cu(?!122\b)\d{3}\b")
            if not h[1].startswith("#")
        ]
        if cu_wheel_hits:
            findings.append(
                GateFinding(
                    gate="G4_rollout_rev689",
                    check_id="QA15",
                    rule="resource_limit",
                    severity="P1",
                    title="Dockerfile 安装了非 cu122 的 CUDA 轮子（注意与内场 CUDA 12.2 兼容性）",
                    reason=(
                        f"{rel_df}:{cu_wheel_hits[0][0]} 出现 `{cu_wheel_hits[0][1]}`；"
                        "内场执行环境以 CUDA 12.2 为基准，非 cu122 轮子存在与宿主驱动或 H20 兼容性风险（不一定必败，需实测确认）。"
                    ),
                    remediation="核验该 wheel 与内场 CUDA 12.2 驱动及 H20 (sm_90) 的兼容性；若终检报 CUDA 错误请对齐 cu121/cu122 兼容栈。",
                    evidence=[f"{rel_df}:{cu_wheel_hits[0][0]}"],
                    track="rollout_rev689",
                )
            )

    # Scan task code for Linux 5.4 Landlock / unshare / DinD / non-workspace writes / sleep -> rollout_rev689
    if bundle.task_root.is_dir():
        for f in sorted(bundle.task_root.rglob("*")):
            if not f.is_file() or "paper_reproduction" in f.parts:
                continue
            txt = bundle.read_text_safe(f)
            if not txt:
                continue
            rel_f = bundle.rel(f)

            if f.suffix.lower() in {".py", ".sh", ".bash", ".c", ".cc", ".cpp", ".rs", ".go"}:
                scan_txt = strip_python_docstrings_and_comments(txt) if f.suffix.lower() == ".py" else txt

                dind_hits = [
                    h
                    for h in find_regex_lines(
                        scan_txt,
                        r"/var/run/docker\.sock|docker\.from_env\s*\(|docker\.DockerClient\s*\(|\bdocker\s+run\b",
                    )
                    if not h[1].startswith("#") and not h[1].startswith("//")
                ]
                if dind_hits:
                    findings.append(
                        GateFinding(
                            gate="G4_rollout_rev689",
                            check_id="H03",
                            rule="harbor_format",
                            severity="P0",
                            title="任务代码疑似依赖宿主 Docker Socket 或运行时启动额外容器（内场严禁）",
                            reason=(
                                f"{rel_f}:{dind_hits[0][0]} 出现 `{dind_hits[0][1]}`；"
                                "官方 `innerfield-deployment.md` 明确规定不支持 Docker-in-Docker、宿主 Docker socket 或任务内另建计算容器。"
                            ),
                            remediation="将计算收敛到当前单容器 sandbox 内的普通子进程中执行。",
                            evidence=[f"{rel_f}:{dind_hits[0][0]}"],
                            track="rollout_rev689",
                        )
                    )

                ll_hits = [
                    h
                    for h in find_regex_lines(
                        scan_txt,
                        r"(?:landlock_create_ruleset|landlock_add_rule|landlock_restrict_self)|\bimport\s+landlock\b|\bfrom\s+landlock\b|\bsyscall\s*\(\s*(?:444|445|446)\b",
                        flags=re.IGNORECASE,
                    )
                    if not h[1].startswith("#") and not h[1].startswith("//")
                ]
                if ll_hits:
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
                                    "内场沙箱内核为 Linux 5.4（Landlock 需 >=5.13），实跑必返 ENOSYS(38)（Case 5）。"
                                ),
                                remediation="按《返修指引》执行 #1 改用 `unshare -Ur`（不重挂 procfs）或 `bubblewrap`，或实现安全降级加可信探针。",
                                evidence=[f"{rel_f}:{ll_hits[0][0]}"],
                                track="rollout_rev689",
                            )
                        )
                    else:
                        findings.append(
                            GateFinding(
                                gate="G4_rollout_rev689",
                                check_id="H03",
                                rule="runtime_failure",
                                severity="P1",
                                title="检测到 Landlock 系统调用（含降级字段，须核验内场 Linux 5.4 是否仍会 fail-closed 退出）",
                                reason=(
                                    f"{rel_f}:{ll_hits[0][0]} 发起 Landlock 系统调用；虽本文件含 `skipped`/`ENOSYS`/`audit_only` 等回退字样，"
                                    "但内场沙箱内核为 Linux 5.4（Landlock 必然返回 ENOSYS），若调用方仍把 `applied=True` 设为硬前置，则全候选将无分退出。"
                                ),
                                remediation="在 L2 核查上游调用链确认 `applied=False` 时不会触发 fail-closed 退出，或按《返修指引》执行 #1 改用 `unshare -Ur` 方案。",
                                evidence=[f"{rel_f}:{ll_hits[0][0]}"],
                                track="rollout_rev689",
                            )
                        )

                findings.extend(_check_unshare_compatibility(rel_f, scan_txt))
                findings.extend(_check_rlimit_nproc_shared_uid_hazard(rel_f, scan_txt))

                if "solution" in f.parts and f.suffix.lower() in {".py", ".sh", ".bash"}:
                    ro_write_hits = [
                        h
                        for h in find_regex_lines(
                            scan_txt,
                            r"(?:>|>>|\bmkdir\b|\bcp\b|\bmv\b|\bopen\s*\([^)]*['\"][wa])\s*['\"]?/(?:root|opt)/",
                        )
                        if not h[1].startswith("#")
                    ]
                    if ro_write_hits:
                        findings.append(
                            GateFinding(
                                gate="G4_rollout_rev689",
                                check_id="B-E02",
                                rule="runtime_failure",
                                severity="P1",
                                title="求解脚本疑似在运行时向非 /workspace 目录（/root 或 /opt）写入文件",
                                reason=(
                                    f"{rel_f}:{ro_write_hits[0][0]} 疑似写入 `/root` 或 `/opt`；"
                                    "《返修指引 rev 689》执行 #5 指出沙箱内非 `/workspace` 目录（含 `/dev`、`/root`、`/opt`、`/tmp`）可能为只读。"
                                ),
                                remediation="将运行时临时文件、缓存和产物统一写到 `/workspace` 下可写子目录（并可通过环境变量重定向 HOME/TMPDIR）。",
                                evidence=[f"{rel_f}:{ro_write_hits[0][0]}"],
                                track="rollout_rev689",
                            )
                        )

                if f.suffix.lower() in {".sh", ".bash", ".py"}:
                    for ln, line in find_regex_lines(scan_txt, r"\bsleep(?:\s+|\(\s*)(\d+(?:\.\d+)?)"):
                        if line.startswith("#"):
                            continue
                        m = re.search(r"\bsleep(?:\s+|\(\s*)(\d+(?:\.\d+)?)", line)
                        if m and float(m.group(1)) >= 60:
                            findings.append(
                                GateFinding(
                                    gate="G4_rollout_rev689",
                                    check_id="B-E03",
                                    rule="runtime_stability",
                                    severity="P1",
                                    title=f"检测到 >=60s 的长固定 sleep ({m.group(1)}s)，存在 1h 预检 AgentTimeoutError 风险",
                                    reason=f"{rel_f}:{ln} 含固定长等待 `{line}`，《返修指引 rev 689》执行 #7 要求移除阻塞性强制 sleep。",
                                    remediation="将固定长 sleep 替换为事件就绪轮询或直接移除。",
                                    evidence=[f"{rel_f}:{ln}"],
                                    track="rollout_rev689",
                                )
                            )

    # Solver instruction.md leaking author-side 3σ calibration duties -> rollout_rev689 P1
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
                        "3σ 属于作者侧准入校准证据要求（G03），建议从面向 Solver 的题面中迁出以避免混淆单次评测契约。"
                    ),
                    remediation="将 3σ 校准论证移入 paper_reproduction/supplement/，instruction.md 仅保留候选实际评测契约。",
                    evidence=[f"{rel_inst}:{sigma_hits[0][0]}"],
                    track="rollout_rev689",
                )
            )

    # G03: Reference normalized score in [0.15, 0.80] -> static_056 P0
    findings.extend(_check_reference_score_band(bundle))

    # Build #1: Package size (>50 GiB is static_056 P0; 20~50 GiB & >5 GiB layer are rollout_rev689 P1)
    total_bytes = 0
    for f in bundle.files:
        try:
            sz = f.stat().st_size
        except OSError:
            continue
        total_bytes += sz
        if sz > 5 * 1024**3 and bundle.rel(f).startswith(bundle.rel_task_root.rstrip("/")):
            findings.append(
                GateFinding(
                    gate="G4_rollout_rev689",
                    check_id="QA15",
                    rule="image_size",
                    severity="P1",
                    title="构建上下文单文件超过 5 GiB（触发镜像单层 Layer 5G 上限风险）",
                    reason=(
                        f"{bundle.rel(f)} 大小达 {sz / (1024**3):.2f} GiB > 5 GiB；"
                        "《返修指引 rev 689》构建 #1 规定镜像单层 Layer 不超过 5G（若确实无法压缩须向平台说明原因）。"
                    ),
                    remediation="优先裁剪或分片资产控制在 5 GiB 以内；若不可压缩须在交付说明中明确理由。",
                    evidence=[bundle.rel(f)],
                    track="rollout_rev689",
                )
            )
    if total_bytes > 20 * 1024**3:
        is_hard = total_bytes > 50 * 1024**3
        findings.append(
            GateFinding(
                gate="G4_rollout_rev689",
                check_id="QA15",
                rule="image_size",
                severity="P0" if is_hard else "P1",
                title=f"题包解包总体积达 {total_bytes / (1024**3):.2f} GiB（硬上限 50 GiB，建议 <=20 GiB）",
                reason="《返修指引 rev 689》与 0.5.6 规范规定题包压缩前体积与镜像体积均不超过 50G。",
                remediation="清理非必需中间检查点或重复数据副本；若确实超限须向平台说明原因。",
                evidence=[bundle.input_path.name],
                track="static_056" if is_hard else "rollout_rev689",
            )
        )

    return findings
