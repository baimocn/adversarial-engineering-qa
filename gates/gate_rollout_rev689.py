#!/usr/bin/env python3
"""Gate 4 (Feishu Build & Rollout Repair Guide rev 689 + ICM + Innerfield Boundary Gate, v4.2):
Strictly calibrated against verbatim Feishu `01-返修指引.md (rev 689)`, `02-ICM构建环境与Dockerfile兼容性.md`,
`innerfield-deployment.md`, and `platform-audit.md` (`B-C01`/`B-C02`):

Hard Blocking (P0 — deterministic platform rejection / kernel crash / illegal architecture):
1. `B-C01`: Exactly ONE `workspace/harbor_task/task.toml` across entire bundle (Case 6).
2. `B-C02`: `task.toml` must NOT configure `docker_image` (internal registry unreachable).
3. `rev 689 #4`: Forbid `snapshot.ubuntu.com` timestamp snapshots.
4. `ICM`: Forbid explicit non-`linux/amd64` target architecture (`--platform=linux/arm64`, etc.).
5. `rev 689 Exec #1 / Case 5`: Unhandled Landlock syscalls (Linux 5.4 `ENOSYS(38)`), unhandled
   `unshare` using `-m/-p/-n/-i/-u/-C/-T` without `-U/-Ur` (`EPERM`), or unhandled `unshare --mount-proc`
   (new `procfs` mount rejected).
6. `innerfield-deployment.md`: Docker-in-Docker / host `/var/run/docker.sock` / spawning extra compute containers.
7. `G03`: Reference normalized score outside `[0.15, 0.80]`.
8. `rev 689 #1`: Total unpacked bundle size > 50 GiB.

High-Risk Advisory (P1 — non-blocking `WARN_HIGH_RISK`; uncertain compatibility or requires platform review):
- `rev 689 Exec #3`: Any CUDA `!= 12.2` base image OR PyTorch `cu118/cu121/cu124/cu126` wheel ("无法保证内部兼容性").
- `rev 689 #6 / ICM`: BuildKit `--mount=type=secret` (fails unless pre-declared to platform; prefer offline).
- `rev 689 #9 / ICM`: Docker Compose files (default single-container flow unsupported; requires separate review —
  DO NOT delete required services to force-fit!).
- `rev 689 #1`: Single file inside build context (`workspace/harbor_task/`) > 5 GiB (5G layer risk) or bundle 20~50 GiB.
- `rev 689 #4`: `snapshot.debian.org` external archive availability risk.
- `ICM`: Build-time `nvidia-smi` / `torch.cuda.is_available()` probing.
- `rev 689 Exec #2`: `task.toml` setting `gpu_types` without `"H20"` (P1); setting `gpu_types` including `"H20"` (P2).
- `rev 689 Exec #5`: Runtime writes targeting read-only non-`/workspace` dirs (`/root`, `/opt`, `/tmp`, `/dev`).
- `rev 689 Exec #6`: CPU stage (`gpus = 0`) locking `cpus` / `memory_mb` in `task.toml`.
- `rev 689 Exec #7`: Hardcoded long `sleep >= 60s` in solution/test scripts (1h precheck `AgentTimeoutError` risk).
- `QA11`: Author-side `3σ` calibration wording remaining in Solver `instruction.md`.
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
                        )
                    )
    return findings


def _check_unshare_compatibility(rel_f: str, scan_txt: str) -> list[GateFinding]:
    """Enforce exact rev 689 Exec #1 Linux 5.4 unshare table:
    - `-m/-p/-n/-i/-u/-C/-T` without `-U`/`-Ur` -> EPERM!
    - `--mount-proc` -> rejected in sandbox!
    """
    findings: list[GateFinding] = []
    has_fallback = bool(re.search(r"\bEPERM\b|\bfallback\b|bwrap|bubblewrap|audit_only|skipped", scan_txt, re.IGNORECASE))

    for ln, line in find_regex_lines(scan_txt, r"\bunshare\b"):
        if line.startswith("#") or line.startswith("//"):
            continue
        if "--mount-proc" in line:
            findings.append(
                GateFinding(
                    gate="G4_rollout_rev689",
                    check_id="H03",
                    rule="runtime_failure",
                    severity="P1" if has_fallback else "P0",
                    title="unshare 使用了 --mount-proc（内场 Linux 5.4 沙箱拒绝重挂 procfs）",
                    reason=(
                        f"{rel_f}:{ln} 调用了 `unshare ... --mount-proc`；"
                        "《返修指引 rev 689》执行 #1 实测新 PID namespace 可以创建，但新 procfs 挂载被内场沙箱拒绝。"
                    ),
                    remediation="移除 `--mount-proc`，改用 `unshare -Ur`（按需加 `-m/-n/-p` 且不重挂 procfs）或 `bubblewrap`。",
                    evidence=[f"{rel_f}:{ln}"],
                )
            )
            continue

        # Check flags after `unshare` for restricted namespaces without `-U` / `--user`
        after = line.split("unshare", 1)[1]
        short_flags = "".join(re.findall(r"(?:^|[\s,'\"])-([A-Za-z]+)", after))
        long_flags = set(re.findall(r"--[a-z-]+", after))
        needs_user_ns = any(ch in short_flags for ch in "mpniuCT") or bool(
            long_flags & {"--mount", "--pid", "--net", "--ipc", "--uts", "--cgroup", "--time"}
        )
        has_user_ns = ("U" in short_flags) or ("--user" in long_flags)
        if needs_user_ns and not has_user_ns:
            findings.append(
                GateFinding(
                    gate="G4_rollout_rev689",
                    check_id="H03",
                    rule="runtime_failure",
                    severity="P1" if has_fallback else "P0",
                    title="unshare 单独创建受限命名空间未配合 -U/-Ur（内场必报 EPERM）",
                    reason=(
                        f"{rel_f}:{ln} 调用了 `{line}`，但未启用 `-U`/`-Ur`（user namespace）；"
                        "《返修指引 rev 689》执行 #1 实测表确认单独使用 `-m/-p/-n/-i/-u/-C/-T` 全部返回 `EPERM`，必须配合 `-Ur`。"
                    ),
                    remediation="在 unshare 参数中加入 `-Ur`（或改用 `bubblewrap`）。",
                    evidence=[f"{rel_f}:{ln}"],
                )
            )
    return findings


def run_gate_rollout_rev689(bundle: TaskBundle) -> list[GateFinding]:
    findings: list[GateFinding] = []

    # Rule 1 (B-C01 / Case 6): Exactly ONE task.toml across the entire bundle, at workspace/harbor_task/task.toml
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
            )
        )

    # Rule 2 (B-C02), Exec #2 (gpu_types / H20), Exec #6 (CPU gpus=0 resource lock)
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
                )
            )

        cfg: dict[str, Any] = bundle.task_config
        for sec_name in ("environment", "agent", "verifier"):
            sec = cfg.get(sec_name)
            if not isinstance(sec, dict):
                continue
            sub_dicts = [sec]
            if isinstance(sec.get("environment"), dict):
                sub_dicts.append(sec["environment"])
            for d in sub_dicts:
                # Exec #6: CPU stage resource lock -> P1
                gpus = d.get("gpus")
                if gpus == 0 and any(k in d for k in ("cpus", "memory_mb", "memory", "cpu")):
                    findings.append(
                        GateFinding(
                            gate="G4_rollout_rev689",
                            check_id="QA15",
                            rule="resource_limit",
                            severity="P1",
                            title="CPU 阶段（gpus=0）在 task.toml 中显式指定了 CPU/内存规格",
                            reason=(
                                f"{rel_toml} 的 `{sec_name}` 段设置了 `gpus = 0` 且指定了 CPU/内存数值；"
                                "《返修指引 rev 689》执行 #6 建议纯 CPU 任务不写 CPU 相关配置（平台默认分配 32核 & 64GB）。"
                            ),
                            remediation="若无特殊内存上限科学约束，可移除纯 CPU 段的 cpus / memory_mb 字段以适配平台默认池。",
                            evidence=[f"{rel_toml}:1"],
                        )
                    )
                # Exec #2: gpu_types compatibility with H20 -> missing H20 is P1, including H20 is P2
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
                                    "《返修指引 rev 689》执行 #2 明确提示其余卡型兼容性无法保证，可能触发 device_type 不满足错误。"
                                ),
                                remediation="按指引建议直接删除 gpu_types；若确须填写，务必包含 \"H20\"。",
                                evidence=[f"{rel_toml}:1"],
                            )
                        )
                    else:
                        findings.append(
                            GateFinding(
                                gate="G4_rollout_rev689",
                                check_id="H03",
                                rule="resource_limit",
                                severity="P2",
                                title=f"task.toml `{sec_name}` 显式填写了 gpu_types（已含 H20，指引建议可省略）",
                                reason="《返修指引 rev 689》执行 #2 建议优先不写 gpu_types；当前已包含 H20，通常兼容。",
                                remediation="保持包含 H20 或视情况移除 gpu_types。",
                                evidence=[f"{rel_toml}:1"],
                            )
                        )

    # Rule 3 (Build #9 + ICM): Docker Compose -> P1 (requires separate review; DO NOT blindly delete services!)
    compose_names = {"docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"}
    for f in bundle.files:
        if f.name.lower() in compose_names and bundle.rel(f).startswith(bundle.rel_task_root.rstrip("/")):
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
                )
            )

    # Scan Dockerfiles: Build #4, #6, ICM arch/GPU, Exec #3 CUDA != 12.2
    for df in bundle.files:
        if df.name != "Dockerfile" and not df.name.endswith(".Dockerfile"):
            continue
        txt = bundle.read_text_safe(df)
        if not txt:
            continue
        rel_df = bundle.rel(df)

        # ICM: Explicit non-linux/amd64 platform -> P0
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
                )
            )

        # Build #6 + Case 1 + ICM: BuildKit secret mount -> P1 (fails unless pre-declared to platform)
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
                )
            )

        # Build #4: snapshot.ubuntu.com -> P0 (explicitly forbidden); snapshot.debian.org -> P1 (availability risk)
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
                )
            )

        # ICM: Build-time GPU usage -> P1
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
                )
            )

        # Exec #3: CUDA != 12.2 (BOTH < 12.2 and > 12.2, plus cu118/cu121/cu124/cu126 wheels) -> P1 (platform doesn't guarantee compatibility)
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
                )
            )

    # Scan task code (`workspace/harbor_task`) for Linux 5.4 Landlock / unshare / DinD / non-workspace writes / sleep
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

                # Innerfield boundary: Docker-in-Docker / host docker.sock -> P0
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
                        )
                    )

                # Exec #1 / Case 5: Linux 5.4 Landlock
                ll_hits = [
                    h
                    for h in find_regex_lines(
                        scan_txt,
                        r"\blandlock_create_ruleset\b|\blandlock_add_rule\b|\blandlock_restrict_self\b|\bimport\s+landlock\b|\bfrom\s+landlock\b|\bsyscall\s*\(\s*(?:444|445|446)\b",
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
                            )
                        )

                # Exec #1: unshare namespace table
                findings.extend(_check_unshare_compatibility(rel_f, scan_txt))

                # Exec #5: Runtime writes to non-/workspace read-only paths (`/root`, `/opt`, `/dev`) in solution/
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
                            )
                        )

                # Exec #7: Hardcoded long sleep >= 60s -> P1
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
                                )
                            )

    # Solver instruction.md leaking author-side 3σ calibration duties -> P1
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
                )
            )

    # G03: Reference normalized score in [0.15, 0.80]
    findings.extend(_check_reference_score_band(bundle))

    # Build #1: Package size (<= 50 GiB P0, 20~50 GiB P1) & build-context single file > 5 GiB (P1 layer risk)
    total_bytes = 0
    for f in bundle.files:
        try:
            sz = f.stat().st_size
        except OSError:
            continue
        total_bytes += sz
        # Only files inside workspace/harbor_task/ can enter a Docker image layer (not expert_evidence/)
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
                title=f"题包解包总体积达 {total_bytes / (1024**3):.2f} GiB（硬上限 50 GiB，建议 <=20 GiB）",
                reason="《返修指引 rev 689》构建 #1 规定题包压缩前体积与镜像体积均不超过 50G。",
                remediation="清理非必需中间检查点或重复数据副本；若确实超限须向平台说明原因。",
                evidence=[bundle.input_path.name],
            )
        )

    return findings
