#!/usr/bin/env python3
"""Gate 1 (0.5.0 -> 0.5.6-current.2 Delta, Official B-C03/B-C04 Sources & Dependency Closure Gate, v4.4):
Strictly aligned with verbatim official `current-standard-policy.md`, `delivery-contract-review.md`,
`platform-audit.md` (B-C03/B-C04/B-P02/B-P07/B-P15), `0.5.6-current.2` (`current.actual_gpu_declaration_conflict`),
`ICM`, and `rev 727` Cases 2/3/4 & Exec #2.

Dual-track separation (v4.4):
- `track="static_056"`: Official 0.5.6-current.2 L0 + Project Required rules (`H04` active reward protocol,
  `QA21` provenance, `H03/QA15/F06` actual GPU declaration alignment against formal run evidence,
  `B-P15`/`B-P14`/`B-P07`/`H03` dependency lock, offline wheelhouse & transitive closure,
  `B-C03`/`B-C04` official sources, `F07` data assets & Git LFS pointers, `QA20` hardcoded secrets).
- `track="rollout_rev689"`: Innerfield build/rollout advisories (`B-P02` trusted=yes / InRelease, multi-key
  `reward.json`, historical superseded dual-reward hygiene, `chmod 777`, `curl | sh`).
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import re

from common import GateFinding, TaskBundle, find_regex_lines, strip_python_docstrings_and_comments

LFS_POINTER_PREFIX = b"version https://git-lfs.github.com/spec/v1"
ASSET_SUFFIXES = {
    ".pt", ".pth", ".ckpt", ".bin", ".safetensors", ".onnx", ".h5", ".hdf5",
    ".npy", ".npz", ".parquet", ".pkl", ".pickle", ".dat", ".tar", ".gz", ".zip", ".model",
}
DATA_ENTITY_SUFFIXES = ASSET_SUFFIXES | {
    ".csv", ".tsv", ".jsonl", ".wav", ".flac", ".png", ".jpg", ".jpeg", ".tif", ".nii", ".edf", ".mat", ".arrow", ".feather",
}
HIGH_FANOUT_PY_PKGS = {
    "torch", "torchvision", "torchaudio", "torch-geometric", "scikit-learn", "sklearn",
    "matplotlib", "scipy", "pandas", "hydra-core", "omegaconf", "transformers",
    "tensorflow", "jax", "pytorch-lightning", "lightning", "timm", "diffusers", "datasets",
}
APT_IGNORE_TOKENS = {
    "apt-get", "apt", "install", "update", "upgrade", "dist-upgrade", "autoremove", "clean",
    "true", "false", "echo", "rm", "mkdir", "chmod", "chown", "ln", "mv", "cp", "cd",
}


def _norm_pep503(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name.strip()).lower()


def _parse_pip_exact_pins(text: str) -> dict[str, tuple[str, int]]:
    pins: dict[str, tuple[str, int]] = {}
    for idx, raw in enumerate(text.splitlines(), start=1):
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        main_part = line.split(";", 1)[0].split("--", 1)[0].strip()
        m = re.match(r"^([A-Za-z0-9_.-]+)(?:\[[^\]]+\])?\s*==\s*([A-Za-z0-9_.+!-]+)$", main_part)
        if m:
            pins[_norm_pep503(m.group(1))] = (m.group(2), idx)
    return pins


def _find_unpinned_pip_specs(text: str) -> list[tuple[int, str]]:
    """Find non-comment pip requirement entries that lack an exact `==` version pin."""
    unpinned: list[tuple[int, str]] = []
    for idx, raw in enumerate(text.splitlines(), start=1):
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        main_part = line.split(";", 1)[0].split("--", 1)[0].strip()
        if not main_part:
            continue
        # Ignore URLs, local wheel/dir installs, VCS refs with @commit
        if re.match(r"^(?:https?://|file://|git\+|\./|\.\./|/)", main_part) or " @ " in main_part:
            continue
        if "==" not in main_part:
            unpinned.append((idx, main_part))
    return unpinned


def _extract_reward_json_val(path: Path) -> tuple[float | None, list[str], str | None]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return None, [], f"JSON 解析失败: {exc}"
    if not isinstance(data, dict):
        return None, [], f"reward.json 顶层必须是对象，实为 {type(data).__name__}"
    keys = list(data.keys())
    if "reward" not in data:
        return None, keys, "reward.json 缺少主键 'reward'"
    val = data["reward"]
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
        return None, keys, f"reward.json['reward'] 不是有限数值: {val!r}"
    return float(val), keys, None


def _extract_reward_txt_val(path: Path) -> tuple[float | None, str | None]:
    try:
        raw = path.read_text(encoding="utf-8").strip()
    except Exception as exc:
        return None, f"文本读取失败: {exc}"
    if not raw:
        return None, "reward.txt 为空"
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    if len(lines) != 1:
        return None, f"reward.txt 应仅含单行标量，实际非空行数={len(lines)}"
    try:
        val = float(lines[0])
    except ValueError:
        return None, f"reward.txt 无法解析为浮点数: {lines[0]!r}"
    if not math.isfinite(val):
        return None, f"reward.txt 非有限数值: {val!r}"
    return val, None


def _is_real_reward_write_line(line: str, window: str, fname: str) -> bool:
    if fname not in line:
        return False
    if re.search(r"re\.compile\s*\(|FORBIDDEN_|blacklist|forbidden", line, re.IGNORECASE):
        return False
    if re.search(r"\brm\s+-f|\bos\.remove\b|\bunlink\s*\(|clean_stale|FORBIDDEN_SOURCE_PATTERNS", window):
        return False
    write_ctx = (
        r"\bopen\s*\([^)]*['\"][wa]|write_text|write_bytes|_atomic_write|atomic_write|json\.dump"
        r"|>\s*[^\s]*reward\.(?:json|txt)|\btee\b|\becho\b.*>\s*|printf\b.*>\s*|shutil\.move|os\.replace"
    )
    return bool(re.search(write_ctx, window))


def _check_pip_req_constraint_conflicts(bundle: TaskBundle) -> list[GateFinding]:
    findings: list[GateFinding] = []
    if not bundle.task_root.is_dir():
        return findings
    by_dir: dict[Path, tuple[list[Path], list[Path]]] = {}
    for p in sorted(bundle.task_root.rglob("*.txt")):
        if "paper_reproduction" in p.parts:
            continue
        lname = p.name.lower()
        if lname.startswith("req") and "constraint" not in lname:
            by_dir.setdefault(p.parent, ([], []))[0].append(p)
        elif "constraint" in lname:
            by_dir.setdefault(p.parent, ([], []))[1].append(p)

    for _, (req_files, con_files) in sorted(by_dir.items()):
        # Check unpinned specs in requirements files (universal 0.5.6 dependency_lock L0!)
        for rf in req_files:
            rtxt = bundle.read_text_safe(rf) or ""
            unpinned = _find_unpinned_pip_specs(rtxt)
            if unpinned:
                sample = ", ".join(s for _, s in unpinned[:5])
                findings.append(
                    GateFinding(
                        gate="G1_056_delta",
                        check_id="H03",
                        rule="dependency_lock",
                        severity="P0",
                        title=f"requirements 存在未精确钉版 (`==`) 的浮动依赖声明 ({len(unpinned)} 项)",
                        reason=(
                            f"{bundle.rel(rf)}:{unpinned[0][0]} 含非精确版本限定 `{sample}`；"
                            "现行标准要求必要 Python 依赖精确锁定版本，不得使用 `>=`/`~=` 或无版本裸包名冒充可复现。"
                        ),
                        remediation=f"将 {bundle.rel(rf)} 中所有必要依赖改为精确 `==` 版本并配齐传递依赖锁。",
                        evidence=[f"{bundle.rel(rf)}:{unpinned[0][0]}"],
                        track="static_056",
                    )
                )

        if not req_files or not con_files:
            continue
        con_pins: dict[str, tuple[str, Path, int]] = {}
        for cf in con_files:
            ctxt = bundle.read_text_safe(cf) or ""
            for pkg, (ver, ln) in _parse_pip_exact_pins(ctxt).items():
                con_pins[pkg] = (ver, cf, ln)
        for rf in req_files:
            rtxt = bundle.read_text_safe(rf) or ""
            for pkg, (rver, rln) in _parse_pip_exact_pins(rtxt).items():
                if pkg in con_pins:
                    cver, cf, cln = con_pins[pkg]
                    if rver != cver:
                        findings.append(
                            GateFinding(
                                gate="G1_056_delta",
                                check_id="B-P15",
                                rule="dependency_lock",
                                severity="P0",
                                title=f"pip 依赖版本冲突：{pkg} 在 requirements 与 constraints 中钉版不一致",
                                reason=(
                                    f"{bundle.rel(rf)}:{rln} 要求 `{pkg}=={rver}`，但同目录约束文件 "
                                    f"{bundle.rel(cf)}:{cln} 限制 `{pkg}=={cver}`；"
                                    "pip 同时传 `-r` 与 `-c` 必然触发 ResolutionImpossible 构建失败（B-P15）。"
                                ),
                                remediation=f"统一 {bundle.rel(rf)} 与 {bundle.rel(cf)} 中 `{pkg}` 的精确版本号。",
                                evidence=[f"{bundle.rel(rf)}:{rln}", f"{bundle.rel(cf)}:{cln}"],
                                track="static_056",
                            )
                        )
    return findings


def _check_dockerfile_dependency_lock_completeness(bundle: TaskBundle, df: Path, df_text: str) -> list[GateFinding]:
    """Universal 0.5.6 dependency_lock checks (task-agnostic):
    1. Online floating APT (neither offline `file:` nor snapshot archive) running `apt-get install` without `=version`.
    2. `pip install -r <req>` installing high-fanout scientific packages without `-c <constraints>` or transitive lockfile.
    """
    findings: list[GateFinding] = []
    rel_df = bundle.rel(df)
    if not rel_df.startswith(bundle.rel_task_root.rstrip("/")):
        return findings

    has_offline_apt = bool(re.search(r"deb\s+(?:\[[^\]]*\]\s+)?file:", df_text))
    has_snapshot_apt = bool(re.search(r"snapshot\.(?:debian|ubuntu)\.org", df_text))

    # Join backslash-continued lines for Dockerfile command inspection
    logical_cmds: list[tuple[int, str]] = []
    buf = ""
    start_ln = 1
    for ln, raw in enumerate(df_text.splitlines(), start=1):
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        if not buf:
            start_ln = ln
        if s.endswith("\\"):
            buf += s[:-1] + " "
            continue
        buf += s
        logical_cmds.append((start_ln, buf))
        buf = ""

    # 1. Floating online apt-get install without `=version`
    if not has_offline_apt and not has_snapshot_apt:
        unpinned_apt: list[str] = []
        first_apt_ln: int | None = None
        for ln, cmd in logical_cmds:
            for seg in re.split(r"&&|\|\||;", cmd):
                m = re.search(r"\bapt(?:-get)?\b[^#]*?\binstall\b(.*)$", seg)
                if not m:
                    continue
                tail = m.group(1)
                for tok in tail.split():
                    tok = tok.strip("'\"()")
                    if not tok or tok.startswith("-") or tok.startswith("$") or "/" in tok or ">" in tok or "<" in tok:
                        continue
                    if tok in APT_IGNORE_TOKENS:
                        continue
                    if "=" not in tok and re.match(r"^[a-z0-9][a-z0-9+.-]+$", tok):
                        if first_apt_ln is None:
                            first_apt_ln = ln
                        if tok not in unpinned_apt:
                            unpinned_apt.append(tok)
        if unpinned_apt and first_apt_ln is not None:
            findings.append(
                GateFinding(
                    gate="G1_056_delta",
                    check_id="H03",
                    rule="dependency_lock",
                    severity="P1",
                    title=f"Dockerfile 浮动在线 APT 安装未锁定系统包版本（共 {len(unpinned_apt)} 个）",
                    reason=(
                        f"{rel_df}:{first_apt_ln} 在浮动在线源上执行 `apt-get install`，未对 "
                        f"`{', '.join(unpinned_apt[:6])}` 指定 `=version`（亦未使用离线仓库或快照源）；"
                        "重复构建时系统依赖版本可能漂移，违反 0.5.6 必要依赖固定锁定要求。"
                    ),
                    remediation="对必要系统包使用 `pkg=version` 钉版，或改用随包离线 apt 仓库固定系统依赖闭包。",
                    evidence=[f"{rel_df}:{first_apt_ln}"],
                    track="static_056",
                )
            )

    # 2. Sparse direct-only requirements.txt without transitive lock / constraints / offline --no-index
    df_dir = df.parent
    has_constraints_in_df = bool(re.search(r"\s(?:-c|--constraint)\s+\S+", df_text))
    has_no_deps_in_df = "--no-deps" in df_text
    has_no_index_in_df = "--no-index" in df_text
    if not has_constraints_in_df and not has_no_deps_in_df and not has_no_index_in_df:
        for ln, cmd in logical_cmds:
            if not re.search(r"\bpip3?\s+install\b", cmd):
                continue
            for m_req in re.finditer(r"(?:-r|--requirement)\s+([^\s;&|]+)", cmd):
                req_name = Path(m_req.group(1).strip("'\"")).name
                req_file = df_dir / req_name
                if not req_file.is_file():
                    continue
                rtxt = bundle.read_text_safe(req_file) or ""
                pins = _parse_pip_exact_pins(rtxt)
                high_fanout = sorted(set(pins) & HIGH_FANOUT_PY_PKGS)
                # Heuristic: sparse direct list (<= 10 packages) containing heavy multi-transitive scientific deps
                if high_fanout and len(pins) <= 10:
                    findings.append(
                        GateFinding(
                            gate="G1_056_delta",
                            check_id="H03",
                            rule="dependency_lock",
                            severity="P1",
                            title=f"pip 安装仅钉少量直接依赖（{len(pins)} 项）且未消费传递依赖锁/constraints",
                            reason=(
                                f"{rel_df}:{ln} 安装 `{bundle.rel(req_file)}`（含 `{', '.join(high_fanout[:4])}` 等高传递扇出依赖，"
                                f"仅 {len(pins)} 项直接钉版），但未配合 `-c constraints.txt`、`--no-deps` 或完整 lockfile；"
                                "重构建时传递运行依赖版本可能随 PyPI 漂移（0.5.6 H03/H04 必查项）。"
                            ),
                            remediation="生成并在 Dockerfile 中消费包含完整传递运行依赖的 `constraints.txt` 或锁定 `requirements.txt`。",
                            evidence=[f"{rel_df}:{ln}", f"{bundle.rel(req_file)}:1"],
                            track="static_056",
                        )
                    )
                    break

    return findings


def _check_offline_deb_packages_match(bundle: TaskBundle, df: Path, df_text: str) -> list[GateFinding]:
    findings: list[GateFinding] = []
    pkg_indices = [
        p
        for p in bundle.files
        if p.name == "Packages" and p.parent.name.lower() in {"debs", "deb", "apt", "offline_debs", "apt-repo", "repo"}
    ]
    if not pkg_indices:
        pkg_indices = [p for p in bundle.files if p.name == "Packages" and "workspace/" in bundle.rel(p)]
    if not pkg_indices:
        return findings

    available: dict[str, set[str]] = {}
    for pidx in pkg_indices:
        ptxt = bundle.read_text_safe(pidx, max_bytes=16 * 1024 * 1024)
        if not ptxt:
            continue
        cur_pkg: str | None = None
        for line in ptxt.splitlines():
            if line.startswith("Package:"):
                cur_pkg = line.split(":", 1)[1].strip()
            elif line.startswith("Version:") and cur_pkg:
                available.setdefault(cur_pkg, set()).add(line.split(":", 1)[1].strip())
            elif not line.strip():
                cur_pkg = None
    if not available:
        return findings

    rel_df = bundle.rel(df)
    logical = ""
    start_ln = 1
    for ln, raw in enumerate(df_text.splitlines(), start=1):
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        if not logical:
            start_ln = ln
        if s.endswith("\\"):
            logical += s[:-1] + " "
            continue
        logical += s
        if re.search(r"\bapt-get\b.*\binstall\b|\bapt\b.*\binstall\b", logical):
            for m in re.finditer(r"(?<![A-Za-z0-9_./-])([a-z0-9][a-z0-9+.-]*)=([0-9][A-Za-z0-9.+:~-]*)", logical):
                pkg, ver = m.group(1), m.group(2)
                if pkg in available and ver not in available[pkg]:
                    findings.append(
                        GateFinding(
                            gate="G1_056_delta",
                            check_id="B-P14",
                            rule="dependency_lock",
                            severity="P0",
                            title=f"离线 APT 钉版失配：Dockerfile 要求 {pkg}={ver} 但本地 Packages 索引缺失该版本",
                            reason=(
                                f"{rel_df}:{start_ln} 要求安装 `{pkg}={ver}`，但包内离线索引 `Packages` 仅提供 "
                                f"`{sorted(available[pkg])}`；断网构建将直接报 Version not found（B-P14 / Case 4）。"
                            ),
                            remediation=f"将 {rel_df}:{start_ln} 的 `{pkg}` 版本对齐离线 Packages 索引，或补入对应 `.deb` 并重建索引。",
                            evidence=[f"{rel_df}:{start_ln}"],
                            track="static_056",
                        )
                    )
        logical = ""
    return findings


def _check_git_lfs_pointers(bundle: TaskBundle) -> list[GateFinding]:
    """Case 3: Detect Git LFS pointer text files masquerading as real binary weights/datasets."""
    findings: list[GateFinding] = []
    if not bundle.task_root.is_dir():
        return findings
    for f in sorted(bundle.task_root.rglob("*")):
        if not f.is_file() or "paper_reproduction" in f.parts:
            continue
        if f.suffix.lower() not in ASSET_SUFFIXES:
            continue
        try:
            sz = f.stat().st_size
            if sz == 0 or sz > 1024:
                continue
            head = f.read_bytes()[:64]
        except OSError:
            continue
        if head.startswith(LFS_POINTER_PREFIX):
            rel_f = bundle.rel(f)
            findings.append(
                GateFinding(
                    gate="G1_056_delta",
                    check_id="F07",
                    rule="data_assets",
                    severity="P0",
                    title="检测到 Git LFS 空壳指针文件冒充真实模型/数据资产（Case 3 必崩项）",
                    reason=(
                        f"{rel_f} 大小仅 {sz} 字节且内容为 Git LFS 指针文本，并非真实二进制权重或数据实体；"
                        "交付物必须包含完整资产实体，严禁仅交 Git LFS 指针。"
                    ),
                    remediation="拉取并替换为真实二进制模型/数据文件实体，并核对 SHA-256。",
                    evidence=[f"{rel_f}:1"],
                    track="static_056",
                )
            )
    return findings


def _check_placeholder_hidden_assets(bundle: TaskBundle) -> list[GateFinding]:
    """Universal 0.5.6 `data_assets` check: if a Verifier hidden/private asset folder carries an
    injection contract (`inject_contract.json`) yet ships ZERO physical data files alongside it,
    flag as P1 (`static_056`) so L2 confirms whether required hidden evaluation assets are missing."""
    findings: list[GateFinding] = []
    tests_dir = bundle.task_root / "tests"
    if not tests_dir.is_dir():
        return findings

    for ic in sorted(tests_dir.rglob("inject_contract.json")):
        asset_dir = ic.parent
        real_entities = [
            p
            for p in asset_dir.rglob("*")
            if p.is_file()
            and p.suffix.lower() in DATA_ENTITY_SUFFIXES
            and not re.match(r"^(?:readme|anchor|inject_contract|manifest|checksum|sha256)", p.name, re.IGNORECASE)
        ]
        if not real_entities:
            findings.append(
                GateFinding(
                    gate="G1_056_delta",
                    check_id="F07",
                    rule="data_assets",
                    severity="P1",
                    title="私有评分资产目录仅含注入契约声明、未检出真实数据实体文件",
                    reason=(
                        f"{bundle.rel(asset_dir)} 包含 `{ic.name}` 注入声明，但目录内未发现任何真实数据实体文件；"
                        "按现行 0.5.6 `data_assets` 规范，若缺少平台侧独立可核托管凭据，独立构建评分将因缺数据无法完成。"
                    ),
                    remediation="核实是否需将真实私有测试数据实体随包打入镜像，或确认平台存在正式可核验的受控注入渠道。",
                    evidence=[f"{bundle.rel(ic)}:1"],
                    track="static_056",
                )
            )
    return findings


def _normalize_gpu_model_token(raw: str) -> str:
    """Normalize GPU model strings from `nvidia-smi` / `task.toml` into canonical comparable tokens.
    Examples:
      'NVIDIA GeForce RTX 4080 SUPER, 32760 MiB' -> 'RTX 4080 SUPER'
      'RTX 4080 SUPER 32GB, 6 concurrent runs'   -> 'RTX 4080 SUPER'
      'NVIDIA A100-SXM4-80GB'                    -> 'A100-SXM4-80GB'
      'Tesla V100-SXM2-32GB'                     -> 'V100-SXM2-32GB'
    """
    s = raw.split(",", 1)[0].split(";", 1)[0].split("(", 1)[0].strip()
    s = re.sub(r"^(?:NVIDIA\s+GeForce\s+|NVIDIA\s+RTX\s+(?=A\d)|NVIDIA\s+|Tesla\s+|Quadro\s+)", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+\d+\s*(?:GB|GiB|MB|MiB)\b.*$", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+", " ", s).strip().upper()
    return s


def _gpu_tokens_match(declared: str, actual: str) -> bool:
    d = _normalize_gpu_model_token(declared)
    a = _normalize_gpu_model_token(actual)
    if not d or not a:
        return False
    if d == a:
        return True
    # Allow family match like declared 'A100' vs actual 'A100-SXM4-80GB' (but NOT 'RTX 4080' vs 'RTX 4090' or 'L20' vs 'RTX 4080 SUPER')
    if a.startswith(d + "-") or d.startswith(a + "-"):
        return True
    return False


def _check_actual_gpu_declaration_alignment(bundle: TaskBundle) -> list[GateFinding]:
    """Universal 0.5.6-current.2 `current.actual_gpu_declaration_conflict` check (`H03 / QA15 / QA17 / F06`):
    When formal B/R run `result.json` files record `hardware.nvidia_smi_gpu_names` (or `matches_declared_gpu_types=False`),
    or `task.toml` explicitly records a measured GPU field (`gpu_measured` / `actual_gpu`), verify that GPU-requesting
    sections (`gpus > 0`) in `task.toml` that declare `gpu_types` include the actual GPU model (e.g. `["H20", "<actual_gpu>"]`)
    rather than an unrelated placeholder like `["H20", "L20"]`.
    """
    findings: list[GateFinding] = []
    if bundle.task_toml_path is None:
        return findings

    cfg = bundle.task_config
    rel_toml = bundle.rel(bundle.task_toml_path)
    archived_markers = {"_retired", "superseded", "historical", "raw_result_json", "nop_trial", "nop_full", "smoke"}

    actual_gpus: dict[str, list[str]] = {}  # canonical_token -> [evidence_paths]

    # 1. Inspect formal B/R `result.json` and top-level summary hardware records
    for p in bundle.files:
        if p.name not in {"result.json", "comparison_summary.json", "summary.json", "hardware.json"}:
            continue
        rel_p = bundle.rel(p)
        low_parts = {seg.lower() for seg in Path(rel_p).parts}
        if low_parts & archived_markers or any(
            any(m in seg.lower() for m in archived_markers) for seg in Path(rel_p).parts
        ):
            continue
        if not (
            rel_p.startswith("optimization_evidence/")
            or "paper_reproduction/supplement/" in rel_p
        ):
            continue
        is_run_json = p.name == "result.json" and any(
            seg in Path(rel_p).parts for seg in ("baseline_runs", "reference_runs")
        )
        is_summary_json = p.name in {"comparison_summary.json", "summary.json", "hardware.json"}
        if not (is_run_json or is_summary_json):
            continue
        txt = bundle.read_text_safe(p)
        if not txt:
            continue
        try:
            obj = json.loads(txt)
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue
        hw = obj.get("hardware")
        if isinstance(hw, str):
            for m_hw in re.finditer(r"\b((?:RTX\s*\d{4}(?:\s*(?:SUPER|TI|D))?|A100|A800|H100|H800|V100|L40S?|T4))\b", hw, re.IGNORECASE):
                tok = _normalize_gpu_model_token(m_hw.group(1))
                if tok and "VGPU" not in tok and "H20" not in tok:
                    actual_gpus.setdefault(tok, []).append(f"{rel_p}:1")
        elif isinstance(hw, dict):
            names = hw.get("nvidia_smi_gpu_names")
            if isinstance(names, str):
                names = [names]
            if isinstance(names, list):
                for raw_n in names:
                    if isinstance(raw_n, str):
                        tok = _normalize_gpu_model_token(raw_n)
                        if tok and "VGPU" not in tok and "H20" not in tok:
                            actual_gpus.setdefault(tok, []).append(f"{rel_p}:1")
            for sub_k, sub_v in hw.items():
                if sub_k != "nvidia_smi_gpu_names" and "historical" not in sub_k.lower() and isinstance(sub_v, str):
                    for m_hw in re.finditer(r"\b((?:RTX\s*\d{4}(?:\s*(?:SUPER|TI|D))?|A100|A800|H100|H800|V100|L40S?|T4))\b", sub_v, re.IGNORECASE):
                        tok = _normalize_gpu_model_token(m_hw.group(1))
                        if tok and "VGPU" not in tok and "H20" not in tok:
                            actual_gpus.setdefault(tok, []).append(f"{rel_p}:1")
        # Also extract structured GPU model from `training.device` (e.g. "cuda (RTX 3080 Ti 12GB)")
        tr = obj.get("training")
        if isinstance(tr, dict) and isinstance(tr.get("device"), str):
            m_dev = re.search(r"((?:RTX|GTX|A100|A800|H100|H800|V100|L20|L40S?|T4)[A-Za-z0-9\s-]*)", tr["device"], re.IGNORECASE)
            if m_dev:
                tok = _normalize_gpu_model_token(m_dev.group(1))
                if tok and "VGPU" not in tok and "H20" not in tok:
                    actual_gpus.setdefault(tok, []).append(f"{rel_p}:1")

    # 2. Inspect explicit structured `gpu_measured` / `actual_gpu` keys inside `task.toml`
    def _scan_toml_measured_gpu(d: object) -> None:
        if isinstance(d, dict):
            for k, v in d.items():
                if k.lower() in {"gpu_measured", "actual_gpu", "measured_gpu"} and isinstance(v, str):
                    tok = _normalize_gpu_model_token(v)
                    if tok and "VGPU" not in tok and "H20" not in tok:
                        actual_gpus.setdefault(tok, []).append(f"{rel_toml}:1")
                else:
                    _scan_toml_measured_gpu(v)

    _scan_toml_measured_gpu(cfg)
    if not actual_gpus:
        return findings

    # 3. Cross-check against GPU-enabled sections in `task.toml` that declare `gpu_types`
    role_sections: list[tuple[str, dict[str, object]]] = []
    for sec_name in ("environment", "agent", "verifier"):
        sec = cfg.get(sec_name)
        if isinstance(sec, dict):
            role_sections.append((f"[{sec_name}]", sec))
            sub_env = sec.get("environment")
            if isinstance(sub_env, dict):
                role_sections.append((f"[{sec_name}.environment]", sub_env))

    mismatched_roles: list[str] = []
    for label, sec in role_sections:
        gpus = sec.get("gpus")
        gpu_types = sec.get("gpu_types")
        if not isinstance(gpus, int) or isinstance(gpus, bool) or gpus <= 0:
            continue
        if not isinstance(gpu_types, list) or not gpu_types:
            continue
        # Check if ANY declared gpu_type matches ANY authoritative actual GPU
        matched = any(
            _gpu_tokens_match(str(decl), act_tok)
            for decl in gpu_types
            for act_tok in actual_gpus
        )
        if not matched:
            mismatched_roles.append(f"{label}.gpu_types={gpu_types!r}")

    if mismatched_roles:
        actual_list = sorted(actual_gpus.keys())
        ev_paths: list[str] = [f"{rel_toml}:1"]
        for tok in actual_list:
            for ep in actual_gpus[tok][:3]:
                if ep not in ev_paths:
                    ev_paths.append(ep)
        findings.append(
            GateFinding(
                gate="G1_056_delta",
                check_id="H03",
                rule="task_contract",
                severity="P0",
                title=(
                    f"task.toml 声明的 gpu_types 与正式校准/耗时实测 GPU ({', '.join(actual_list)}) 冲突 "
                    "(0.5.6-current.2 `current.actual_gpu_declaration_conflict`)"
                ),
                reason=(
                    f"{rel_toml} 中 {'; '.join(mismatched_roles)} 未包含已提交正式 B/R `result.json` "
                    f"(`hardware.nvidia_smi_gpu_names`) 或 `gpu_measured` 证实的实际运行卡型 `{actual_list}`。"
                    "现行 `0.5.6-current.2` 与《返修指引 rev 727》要求 `gpu_types` 首项保留 `H20`、第二项如实填写专家实际使用卡型。"
                ),
                remediation=(
                    f"将 {rel_toml} 中申请 GPU 角色的 `gpu_types` 改为 `[\"H20\", \"{actual_list[0]}\"]` 并同步相邻卡型说明"
                    "（保留原 B/R/U 分数与时间预算，无需换卡重跑）。"
                ),
                evidence=ev_paths[:6],
                track="static_056",
            )
        )
    return findings


def _extract_wheelhouse_packages(wheel_dir: Path) -> dict[str, set[str]]:
    """Collect PEP-503 normalized `{pkg_name: {versions}}` from local `*.whl` and source archives in `wheel_dir`."""
    avail: dict[str, set[str]] = {}
    if not wheel_dir.is_dir():
        return avail
    for f in wheel_dir.iterdir():
        if not f.is_file():
            continue
        name = f.name
        if name.endswith(".whl"):
            parts = name[:-4].split("-")
            if len(parts) >= 5:
                pkg = _norm_pep503(parts[0])
                ver = parts[1]
                avail.setdefault(pkg, set()).add(ver)
        else:
            for suf in (".tar.gz", ".tgz", ".zip", ".tar.bz2"):
                if name.endswith(suf):
                    stem = name[: -len(suf)]
                    m = re.match(r"^(.+)-([0-9][A-Za-z0-9_.+!-]*)$", stem)
                    if m:
                        avail.setdefault(_norm_pep503(m.group(1)), set()).add(m.group(2))
                    break
    return avail


def _check_offline_wheelhouse_completeness(bundle: TaskBundle, df: Path, df_text: str) -> list[GateFinding]:
    """Universal offline pip closure check (`B-P07 / B-P15`):
    When a Dockerfile runs `pip install ... --no-index ... --find-links <dir> -r <req>`, verify that every
    unconditionally pinned `pkg==ver` in `<req>` exists in the copied local wheelhouse directory."""
    findings: list[GateFinding] = []
    rel_df = bundle.rel(df)
    if not rel_df.startswith(bundle.rel_task_root.rstrip("/")):
        return findings

    # Map container destination paths -> local source dirs from COPY/ADD instructions
    df_dir = df.parent
    dest_to_src_dir: dict[str, Path] = {}
    logical_cmds: list[tuple[int, str]] = []
    buf = ""
    start_ln = 1
    for ln, raw in enumerate(df_text.splitlines(), start=1):
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        if not buf:
            start_ln = ln
        if s.endswith("\\"):
            buf += s[:-1] + " "
            continue
        buf += s
        m_cp = re.match(r"^(?:COPY|ADD)\s+(.*)$", buf, flags=re.IGNORECASE)
        if m_cp:
            rest = re.sub(r"--\S+\s*", "", m_cp.group(1)).strip()
            toks = rest.split()
            if len(toks) >= 2:
                src_cand = (df_dir / toks[0].strip("'\"")).resolve()
                if src_cand.is_dir():
                    dest_to_src_dir[toks[-1].strip("'\"").rstrip("/")] = src_cand
        logical_cmds.append((start_ln, buf))
        buf = ""

    for ln, cmd in logical_cmds:
        for seg in re.split(r"&&|\|\||;", cmd):
            if not re.search(r"\bpip3?\s+install\b", seg) or "--no-index" not in seg:
                continue
            m_fl = re.search(r"(?:-f|--find-links)(?:=|\s+)([^\s;&|]+)", seg)
            if not m_fl:
                continue
            fl_dest = m_fl.group(1).strip("'\"").rstrip("/")
            wheel_dir = dest_to_src_dir.get(fl_dest)
            if wheel_dir is None:
                cand_local = df_dir / Path(fl_dest).name
                if cand_local.is_dir():
                    wheel_dir = cand_local
            if wheel_dir is None or not wheel_dir.is_dir():
                continue

            avail = _extract_wheelhouse_packages(wheel_dir)
            if not avail:
                continue

            for m_req in re.finditer(r"(?:-r|--requirement)(?:=|\s+)([^\s;&|]+)", seg):
                req_dest = m_req.group(1).strip("'\"")
                req_file = df_dir / Path(req_dest).name
                if not req_file.is_file():
                    continue
                rtxt = bundle.read_text_safe(req_file) or ""
                missing: list[str] = []
                first_miss_ln = 1
                for r_ln, raw_r in enumerate(rtxt.splitlines(), start=1):
                    line_r = raw_r.split("#", 1)[0].strip()
                    if not line_r or line_r.startswith("-"):
                        continue
                    # Skip conditional environment marker lines (e.g. `; python_version < "3.9"` or `; sys_platform == "win32"`)
                    if ";" in line_r:
                        marker = line_r.split(";", 1)[1].lower()
                        if "win32" in marker or "darwin" in marker or "python_version" in marker:
                            continue
                    main_r = line_r.split(";", 1)[0].split("--", 1)[0].strip()
                    m_pin = re.match(r"^([A-Za-z0-9_.-]+)(?:\[[^\]]+\])?\s*==\s*([A-Za-z0-9_.+!-]+)$", main_r)
                    if not m_pin:
                        continue
                    pkg_norm = _norm_pep503(m_pin.group(1))
                    ver_pin = m_pin.group(2)
                    vers = avail.get(pkg_norm, set())
                    if ver_pin not in vers and not any(v.startswith(ver_pin + "+") for v in vers):
                        if not missing:
                            first_miss_ln = r_ln
                        missing.append(f"{m_pin.group(1)}=={ver_pin}")
                if missing:
                    findings.append(
                        GateFinding(
                            gate="G1_056_delta",
                            check_id="B-P07",
                            rule="dependency_lock",
                            severity="P0",
                            title=f"离线 pip wheelhouse 缺失已钉版依赖安装包（共 {len(missing)} 项）",
                            reason=(
                                f"{rel_df}:{ln} 以 `--no-index --find-links {fl_dest}` 离线安装 `{bundle.rel(req_file)}`，"
                                f"但本地目录 `{bundle.rel(wheel_dir)}` 中未找到 `{', '.join(missing[:5])}` 对应的 `.whl`/源码包，"
                                "断网镜像构建将必然报 `No matching distribution found`（B-P07 / B-P15）。"
                            ),
                            remediation=f"将缺失版本 `{', '.join(missing[:5])}` 对应的兼容 wheel 补入 `{bundle.rel(wheel_dir)}`。",
                            evidence=[f"{rel_df}:{ln}", f"{bundle.rel(req_file)}:{first_miss_ln}"],
                            track="static_056",
                        )
                    )
    return findings


def _check_contaminated_lineage_adoption(bundle: TaskBundle) -> list[GateFinding]:
    """Universal 0.5.6-current.2 `QA18` (`lineage.current_adoption_of_hidden_feedback_selected_method`) check:
    If `expert_evidence/run_summary.json` (or `best_method/` docs) discloses that historical agent/best-method
    runs used a pre-split dataset overlapping with current Hidden evaluation data, yet `validation.best_method_rerun_passed`
    remains `true` (or `best_method` is still claimed as compliant adopted evidence rather than `historical_invalid`),
    flag `static_056` `P0` (`QA18 / private_boundary`)."""
    findings: list[GateFinding] = []
    rs_path = bundle.source_root / "expert_evidence" / "run_summary.json"
    rs_txt = bundle.read_text_safe(rs_path)
    if not rs_txt:
        return findings
    try:
        rs_obj = json.loads(rs_txt)
    except Exception:
        return findings
    if not isinstance(rs_obj, dict):
        return findings

    val_sec = rs_obj.get("validation")
    if not isinstance(val_sec, dict) or val_sec.get("best_method_rerun_passed") is not True:
        return findings

    # Inspect ONLY the structured `agent_execution[*].task_binding.dev_dataset` & `task_version_comparison.dimensions.dev`
    # fields (never unrelated repair changelog notes!) to see if the dev dataset used for method selection overlapped Hidden
    dev_Texts: list[str] = []
    for ae in rs_obj.get("agent_execution") or []:
        if isinstance(ae, dict) and isinstance(ae.get("task_binding"), dict):
            dd = ae["task_binding"].get("dev_dataset")
            if isinstance(dd, str):
                dev_Texts.append(dd)
    tvc = rs_obj.get("task_version_comparison")
    if isinstance(tvc, dict) and isinstance(tvc.get("dimensions"), dict):
        dev_dim = tvc["dimensions"].get("dev")
        if isinstance(dev_dim, (dict, str)):
            dev_Texts.append(json.dumps(dev_dim, ensure_ascii=False))

    joined_dev = "\n".join(dev_Texts)
    has_split_contamination = False
    for line in joined_dev.splitlines():
        if re.search(r"无[^\n，。；]{0,8}(?:重叠|泄露|泄漏|污染)|不[^\n，。；]{0,8}(?:包含|重叠)", line):
            continue
        if re.search(
            r"(?:包含|涵盖|∪|overlap|contains?|shared\s+with)[^\n\"。；]{0,36}(?:Hidden|私有评测)"
            r"|(?:已作废|invalid)[^\n\"。；]{0,36}(?:对称|两轨同用)"
            r"|(?:对称|两轨同用)[^\n\"。；]{0,36}(?:已作废|invalid|泄露|泄漏)",
            line,
            flags=re.IGNORECASE,
        ):
            has_split_contamination = True
            break

    if has_split_contamination:
        rel_rs = bundle.rel(rs_path)
        ev = [f"{rel_rs}:1"]
        bm_readme = bundle.source_root / "expert_evidence" / "best_method" / "README.md"
        if bm_readme.is_file():
            ev.append(f"{bundle.rel(bm_readme)}:1")
        findings.append(
            GateFinding(
                gate="G1_056_delta",
                check_id="QA18",
                rule="private_boundary",
                severity="P0",
                title=(
                    "expert_evidence 仍将受旧集/Hidden 重叠污染的候选方法列为当前有效采用依据 "
                    "(0.5.6-current.2 `lineage.current_adoption_of_hidden_feedback_selected_method`)"
                ),
                reason=(
                    f"{rel_rs} 披露历史运行使用的开发集与现行 Hidden 存在重叠/拆分前同源污染，"
                    "但 `validation.best_method_rerun_passed` 仍为 `true`（未撤销其作为本次最佳方法/能力验证的合规采用依据）；"
                    "按 `0.5.6-current.2` QA18，两侧对称污染或事后干净重训均不能证明方法选择来源未受私有反馈影响。"
                ),
                remediation=(
                    "撤销受污染历史轮次及其同源 rerun 作为本次最佳方法/validation 合规采用依据，统一标为 `historical_invalid`"
                    "（保留原始轨迹与分数不删改），将当前正式采用显式绑定至独立未受污染的 Oracle / 正式 B-R 证据。"
                ),
                evidence=ev,
                track="static_056",
            )
        )
    return findings


def run_gate_056_delta(bundle: TaskBundle) -> list[GateFinding]:
    findings: list[GateFinding] = []

    # 1. Scan ALL directories in bundle for reward.json / reward.txt
    reward_dirs: dict[Path, dict[str, Path]] = {}
    for f in bundle.files:
        if f.name in {"reward.json", "reward.txt"}:
            reward_dirs.setdefault(f.parent, {})[f.name] = f

    for dpath, entries in sorted(reward_dirs.items()):
        rjson = entries.get("reward.json")
        rtxt = entries.get("reward.txt")
        j_val: float | None = None
        t_val: float | None = None

        if rjson is not None:
            j_val, j_keys, j_err = _extract_reward_json_val(rjson)
            rel_j = bundle.rel(rjson)
            is_hist_j = rel_j.startswith("expert_evidence/") or rel_j.startswith("optimization_evidence/")
            if j_err:
                findings.append(
                    GateFinding(
                        gate="G1_056_delta",
                        check_id="B-S03",
                        rule="reward_protocol",
                        severity="P1" if is_hist_j else "P0",
                        title="reward.json 数值或结构非法",
                        reason=f"{rel_j} 存在协议缺陷：{j_err}",
                        remediation="确保正式 reward.json 为合法有限数值对象（历史非选中目录如已废弃请标明或清理）。",
                        evidence=[f"{rel_j}:1"],
                        track="rollout_rev689" if is_hist_j else "static_056",
                    )
                )
            elif len(j_keys) > 1 and "workspace/" in rel_j:
                findings.append(
                    GateFinding(
                        gate="G1_056_delta",
                        check_id="F07",
                        rule="reward_protocol",
                        severity="P1",
                        title="workspace 内 reward.json 含多余顶层键（内场终检要求单键值）",
                        reason=(
                            f"{rel_j} 含多个顶层键 {j_keys}；虽然静态 0.5.6 允许含主 reward 键的 JSON，"
                            "但《返修指引 rev 689》执行 #4 要求仅写入单键值 `{\"reward\": value}`。"
                        ),
                        remediation="在不破坏题面承诺的前提下，将正式 reward.json 收敛为单键值，辅助诊断移至独立文件。",
                        evidence=[f"{rel_j}:1"],
                        track="rollout_rev689",
                    )
                )

        if rtxt is not None:
            t_val, t_err = _extract_reward_txt_val(rtxt)
            rel_t = bundle.rel(rtxt)
            is_hist_t = rel_t.startswith("expert_evidence/") or rel_t.startswith("optimization_evidence/")
            if t_err:
                findings.append(
                    GateFinding(
                        gate="G1_056_delta",
                        check_id="B-S03",
                        rule="reward_protocol",
                        severity="P1" if is_hist_t else "P0",
                        title="reward.txt 数值或结构非法",
                        reason=f"{rel_t} 存在协议缺陷：{t_err}",
                        remediation="确保 reward.txt 仅包含单行有限浮点数。",
                        evidence=[f"{rel_t}:1"],
                        track="rollout_rev689" if is_hist_t else "static_056",
                    )
                )

        if rjson is not None and rtxt is not None and j_val is not None and t_val is not None:
            diff = abs(j_val - t_val)
            rel_j = bundle.rel(rjson)
            rel_t = bundle.rel(rtxt)
            is_hist = (
                rel_j.startswith("expert_evidence/")
                or rel_j.startswith("optimization_evidence/")
                or any(tag in rel_j for tag in ("historical", "repair", "nop_trial", "nop_full"))
            )
            is_explicitly_archived = any(
                tag in rel_j.lower() for tag in ("superseded", "historical", "/repair/", "_old")
            )
            # Check sibling metadata marking a historical trial as explicitly superseded/archived
            if is_hist and not is_explicitly_archived:
                for sib_name in ("verdict.json", "result.json", "README.md"):
                    for cand_dir in (dpath, dpath.parent):
                        sib = cand_dir / sib_name
                        sib_txt = bundle.read_text_safe(sib) or ""
                        if re.search(r"superseded|non-formal|非正式|历史归档|已替代|historical_record", sib_txt, re.IGNORECASE):
                            is_explicitly_archived = True
                            break

            # Use 1e-4 tolerance to avoid flagging normal %.6f decimal rounding as numerical disagreement
            if diff > 1e-4:
                findings.append(
                    GateFinding(
                        gate="G1_056_delta",
                        check_id="H04",
                        rule="reward_protocol",
                        severity="P1" if is_hist else "P0",
                        title="同目录双 reward 文件数值实质不一致（0.5.6 唯一主分审计项）",
                        reason=(
                            f"目录 {bundle.rel(dpath)} 下同时存在 reward.json ({j_val!r}) 与 "
                            f"reward.txt ({t_val!r})，绝对差 {diff:.3e} > 1e-4。"
                        ),
                        remediation="核实权威主分文件并移除冗余失效侧文件（严禁伪造未运行分数）。",
                        evidence=[f"{rel_j}:1", f"{rel_t}:1"],
                        track="rollout_rev689" if is_explicitly_archived else "static_056",
                    )
                )
            else:
                findings.append(
                    GateFinding(
                        gate="G1_056_delta",
                        check_id="CS03" if is_hist else "H04",
                        rule="reward_protocol",
                        severity=("P2" if is_explicitly_archived else "P1") if is_hist else "P0",
                        title="同目录并存 reward.json 与 reward.txt（双正式落点风险）",
                        reason=(
                            f"目录 {bundle.rel(dpath)} 同时包含 reward.json 与 reward.txt（数值在 1e-4 容差内一致），"
                            "现行标准要求同次正式运行只输出一种正式 reward 文件。"
                        ),
                        remediation="核实权威读取文件并在非归档目录中移除冗余格式文件（历史归档目录需显式标注非正式/已替代）。",
                        evidence=[f"{rel_j}:1", f"{rel_t}:1"],
                        track="rollout_rev689" if is_explicitly_archived else "static_056",
                    )
                )

    # Check if active verifier executable scripts in tests/ actually WRITE both reward.json and reward.txt
    tests_dir = bundle.task_root / "tests"
    if tests_dir.is_dir():
        writes_json: list[str] = []
        writes_txt: list[str] = []
        for tf in sorted(tests_dir.rglob("*")):
            if tf.suffix.lower() not in {".py", ".sh", ".bash"}:
                continue
            txt = bundle.read_text_safe(tf)
            if not txt:
                continue
            rel_tf = bundle.rel(tf)
            cleaned = strip_python_docstrings_and_comments(txt) if tf.suffix.lower() == ".py" else txt
            lines = cleaned.splitlines()
            for idx, raw_line in enumerate(lines, start=1):
                s = raw_line.strip()
                if not s or s.startswith("#"):
                    continue
                window = "\n".join(lines[max(0, idx - 3) : min(len(lines), idx + 4)])
                if _is_real_reward_write_line(s, window, "reward.json"):
                    writes_json.append(f"{rel_tf}:{idx}")
                if _is_real_reward_write_line(s, window, "reward.txt"):
                    writes_txt.append(f"{rel_tf}:{idx}")
        if writes_json and writes_txt:
            findings.append(
                GateFinding(
                    gate="G1_056_delta",
                    check_id="H04",
                    rule="reward_protocol",
                    severity="P0",
                    title="正式评测脚本同时写出 reward.json 与 reward.txt（违反二选一规范）",
                    reason=(
                        "tests/ 可执行评测脚本中同时检测到对 reward.json 与 reward.txt 的实际写入逻辑；"
                        "现行标准要求每次执行只允许产出一种正式奖励文件。"
                    ),
                    remediation="统一 tests/ 仅写出单一正式奖励文件（推荐单键值 /logs/verifier/reward.json），仅在启动清理阶段删除旧文件。",
                    evidence=writes_json[:2] + writes_txt[:2],
                    track="static_056",
                )
            )

    # 2. Waiver prerequisite backfire check
    waiver_hits: list[str] = []
    for f in bundle.files:
        if f.suffix.lower() not in {".json", ".md", ".yaml", ".yml", ".toml", ".txt"}:
            continue
        txt = bundle.read_text_safe(f)
        if not txt:
            continue
        for ln, _ in find_regex_lines(txt, r"historical_calibration_source_gap|historical_reward_format"):
            waiver_hits.append(f"{bundle.rel(f)}:{ln}")
    if waiver_hits:
        findings.append(
            GateFinding(
                gate="G1_056_delta",
                check_id="CS03",
                rule="reference_calibration",
                severity="P1",
                title="检测到历史豁免枚举声明（0.5.6 无默认历史豁免，注意前置条件反噬）",
                reason=(
                    "包内声明了 historical_calibration_source_gap 或 historical_reward_format。"
                    "现行 0.5.0/0.5.6 标准明确无默认历史豁免，若当前评测协议或锚点已变更，旧豁免依据将直接失效。"
                ),
                remediation="核验当前协议与已交校准轨迹是否同协议绑定；若已有现行协议实跑证据，请清理过时豁免字段。",
                evidence=waiver_hits[:5],
                track="static_056",
            )
        )

    # 3. Adopted method provenance binding (`QA21 / artifact_binding`)
    supp_dirs = [
        bundle.task_root / "paper_reproduction" / "supplement",
        bundle.source_root / "paper_reproduction" / "supplement",
    ]
    for sdir in supp_dirs:
        if not sdir.is_dir():
            continue
        adopted_id: str | None = None
        adopted_ev: str | None = None
        for jf in sorted(sdir.rglob("*.json")):
            txt = bundle.read_text_safe(jf)
            if not txt:
                continue
            try:
                obj = json.loads(txt)
            except Exception:
                continue
            if isinstance(obj, dict) and isinstance(obj.get("adopted_method_id"), str):
                adopted_id = obj["adopted_method_id"].strip()
                adopted_ev = f"{bundle.rel(jf)}:1"
                break
        if adopted_id and adopted_id != "paper_faithful":
            prov_candidates = list(sdir.rglob("provenance.json"))
            if not prov_candidates:
                findings.append(
                    GateFinding(
                        gate="G1_056_delta",
                        check_id="QA21",
                        rule="artifact_binding",
                        severity="P0",
                        title="非 paper_faithful 采用方法缺失 provenance.json 溯源绑定",
                        reason=(
                            f"补充材料声明 adopted_method_id={adopted_id!r} (!= 'paper_faithful')，"
                            "但未找到 adopted_method/provenance.json 溯源绑定文件。"
                        ),
                        remediation="补充 adopted_method/provenance.json，如实绑定采用方法的来源轮次、代码哈希与验证证据。",
                        evidence=[adopted_ev or bundle.rel(sdir)],
                        track="static_056",
                    )
                )

    # 4. Actual GPU declaration alignment, contaminated lineage adoption, pip conflicts/unpinned, Git LFS pointers, placeholder hidden assets
    findings.extend(_check_actual_gpu_declaration_alignment(bundle))
    findings.extend(_check_contaminated_lineage_adoption(bundle))
    findings.extend(_check_pip_req_constraint_conflicts(bundle))
    findings.extend(_check_git_lfs_pointers(bundle))
    findings.extend(_check_placeholder_hidden_assets(bundle))

    # 5. Dockerfile official sources (B-C03 / B-C04), dependency lock completeness, offline APT/wheelhouse integrity, security hygiene
    for df in bundle.files:
        if df.name != "Dockerfile" and not df.name.endswith(".Dockerfile"):
            continue
        txt = bundle.read_text_safe(df)
        if not txt:
            continue
        rel_df = bundle.rel(df)

        # Universal 0.5.6 dependency lock completeness (apt + transitive pip + offline wheelhouse)
        findings.extend(_check_dockerfile_dependency_lock_completeness(bundle, df, txt))
        findings.extend(_check_offline_wheelhouse_completeness(bundle, df, txt))

        # B-P02 & ICM (rollout_rev689 track): Disabling APT/TLS signature verification
        insecure_hits = [
            h
            for h in find_regex_lines(
                txt,
                r"trusted=yes|Acquire::AllowInsecureRepositories|AllowUnauthenticated|--allow-unauthenticated|--no-check-certificate|curl\s+[^#\n]*-[A-Za-z]*k\b",
            )
            if not h[1].startswith("#")
        ]
        if insecure_hits:
            findings.append(
                GateFinding(
                    gate="G1_056_delta",
                    check_id="B-P02",
                    rule="dependency_lock",
                    severity="P1",
                    title="Dockerfile 存在关闭签名或 TLS 校验的配置（违反 B-P02 / ICM 规范）",
                    reason=(
                        f"{rel_df}:{insecure_hits[0][0]} 出现 `{insecure_hits[0][1]}`；"
                        "官方平台专项 B-P02 与《ICM 兼容性说明》明确规定不得用 `trusted=yes`、关闭签名或跳过 TLS 校验绕过安装报错。"
                    ),
                    remediation="保留签名/TLS 校验；离线 APT 仓库应随包交付原签名 InRelease 文件并校验（见 rev 689 Case 2）。",
                    evidence=[f"{rel_df}:{insecure_hits[0][0]}"],
                    track="rollout_rev689",
                )
            )

        local_apt_hits = [h for h in find_regex_lines(txt, r"deb\s+(\[[^\]]*\]\s+)?file:") if not h[1].startswith("#")]
        if local_apt_hits:
            has_inrelease = any(p.name in {"InRelease", "Release.gpg"} for p in bundle.files)
            if not has_inrelease:
                findings.append(
                    GateFinding(
                        gate="G1_056_delta",
                        check_id="B-P02",
                        rule="dependency_lock",
                        severity="P1",
                        title="本地 file: apt 仓库未检出 InRelease / Release.gpg 签名索引文件",
                        reason=(
                            f"{rel_df}:{local_apt_hits[0][0]} 使用了本地 `file:` apt 源，但包内未发现 `InRelease` / `Release.gpg`；"
                            "按 rev 689 Case 2 与 B-P02，离线 apt 仓库应随包保留签名索引与校验链。"
                        ),
                        remediation="在离线 apt 仓库目录补齐 `InRelease`（或完整校验清单），避免使用 `trusted=yes` 绕过签名。",
                        evidence=[f"{rel_df}:{local_apt_hits[0][0]}"],
                        track="rollout_rev689",
                    )
                )
            findings.extend(_check_offline_deb_packages_match(bundle, df, txt))

        # B-C03: Third-party PPA (P0, static_056) & unofficial mirror domains (P1, static_056)
        ppa_hits = [
            h
            for h in find_regex_lines(txt, r"add-apt-repository\s+.*ppa:|ppa\.launchpad(?:content)?\.net")
            if not h[1].startswith("#")
        ]
        if ppa_hits:
            findings.append(
                GateFinding(
                    gate="G1_056_delta",
                    check_id="B-C03",
                    rule="third_party_source",
                    severity="P0",
                    title="Dockerfile 引入未经批准的第三方 PPA 源（违反 B-C03）",
                    reason=f"{rel_df}:{ppa_hits[0][0]} 使用了第三方 PPA (`{ppa_hits[0][1]}`)，违反 B-C03 官方包源延续必需规则。",
                    remediation="移除第三方 PPA，改用发行版官方源或经批准的离线依赖闭包。",
                    evidence=[f"{rel_df}:{ppa_hits[0][0]}"],
                    track="static_056",
                )
            )

        mirror_hits = [
            h
            for h in find_regex_lines(
                txt,
                r"mirrors\.tuna\.tsinghua\.edu\.cn|pypi\.tuna\.tsinghua\.edu\.cn|mirrors\.aliyun\.com|mirrors\.ustc\.edu\.cn|pypi\.douban(?:io)?\.com|mirrors\.cloud\.tencent\.com|repo\.huaweicloud\.com",
                flags=re.IGNORECASE,
            )
            if not h[1].startswith("#")
        ]
        if mirror_hits:
            findings.append(
                GateFinding(
                    gate="G1_056_delta",
                    check_id="B-C03",
                    rule="third_party_source",
                    severity="P1",
                    title="Dockerfile 配置了清华/阿里等非官方镜像源（B-C03 严审项）",
                    reason=(
                        f"{rel_df}:{mirror_hits[0][0]} 引用了非官方镜像源 (`{mirror_hits[0][1]}`)；"
                        "官方平台专项 B-C03 规定非 npm 依赖应使用生态官方源，不配置清华等非官方镜像（除非另有平台批准依据）。"
                    ),
                    remediation="恢复发行版/PyPI 生态官方源（或改为同版本离线依赖包，切勿借换源删除版本锁或校验）。",
                    evidence=[f"{rel_df}:{mirror_hits[0][0]}"],
                    track="static_056",
                )
            )

        # B-C04: Actual npm package installation must configure registry https://bnpm.byted.org
        npm_install_hits = [
            h
            for h in find_regex_lines(txt, r"\b(?:npm|yarn|pnpm)\s+(?:install|ci|add)\b")
            if not h[1].startswith("#")
        ]
        if npm_install_hits and "bnpm.byted.org" not in txt:
            findings.append(
                GateFinding(
                    gate="G1_056_delta",
                    check_id="B-C04",
                    rule="third_party_source",
                    severity="P0",
                    title="使用 npm 安装依赖但未按 B-C04 配置指定源 https://bnpm.byted.org",
                    reason=(
                        f"{rel_df}:{npm_install_hits[0][0]} 执行了 `{npm_install_hits[0][1]}`，"
                        "但 Dockerfile 中未检测到 `https://bnpm.byted.org` 配置（B-C04 为平台延续必需项）。"
                    ),
                    remediation="在执行 npm 安装前添加 `npm config set registry https://bnpm.byted.org` 或等效 `.npmrc` 配置。",
                    evidence=[f"{rel_df}:{npm_install_hits[0][0]}"],
                    track="static_056",
                )
            )

        # chmod 777 & curl|sh (P1 rollout_rev689 per ICM)
        c777 = [h for h in find_regex_lines(txt, r"\bchmod\b.*\b0?777\b") if not h[1].startswith("#")]
        if c777:
            findings.append(
                GateFinding(
                    gate="G1_056_delta",
                    check_id="H03",
                    rule="harbor_format",
                    severity="P1",
                    title="Dockerfile 使用 chmod 777 粗放赋权（ICM 规范预警）",
                    reason=f"{rel_df}:{c777[0][0]} 出现 `chmod 777`，ICM 明确禁止以统一 chmod 777 兜底权限问题。",
                    remediation="按具体文件、运行用户和读写需求精确赋权（如 `chmod 755` / `chmod 644`）。",
                    evidence=[f"{rel_df}:{c777[0][0]}"],
                    track="rollout_rev689",
                )
            )

        pipe_sh = [
            h for h in find_regex_lines(txt, r"\b(?:curl|wget)\b[^#\n]*\|\s*(?:ba)?sh\b") if not h[1].startswith("#")
        ]
        if pipe_sh:
            findings.append(
                GateFinding(
                    gate="G1_056_delta",
                    check_id="H03",
                    rule="dependency_lock",
                    severity="P1",
                    title="Dockerfile 存在远程下载管道直接执行（curl/wget | sh）",
                    reason=f"{rel_df}:{pipe_sh[0][0]} 直接管道执行远端脚本，不可复现且内场网络受限时易失败。",
                    remediation="改为离线固定哈希安装包或发行版锁定包。",
                    evidence=[f"{rel_df}:{pipe_sh[0][0]}"],
                    track="rollout_rev689",
                )
            )

    # 6. Secret/credential leak scan in workspace/harbor_task (P0, static_056)
    secret_rx = re.compile(r"\b(?:AKIA[0-9A-Z]{16}|ghp_[A-Za-z0-9]{30,}|sk-[A-Za-z0-9]{24,}|hf_[A-Za-z0-9]{25,})\b")
    if bundle.task_root.is_dir():
        for f in sorted(bundle.task_root.rglob("*")):
            if not f.is_file() or f.stat().st_size > 1024 * 1024:
                continue
            txt = bundle.read_text_safe(f)
            if not txt:
                continue
            shits = find_regex_lines(txt, secret_rx)
            if shits:
                findings.append(
                    GateFinding(
                        gate="G1_056_delta",
                        check_id="QA20",
                        rule="harbor_format",
                        severity="P0",
                        title="题包内疑似硬编码真实 API Key / Token 凭据",
                        reason=f"{bundle.rel(f)}:{shits[0][0]} 匹配高危密钥前缀模式，交付物严禁包含任何凭据明文。",
                        remediation="立即清除硬编码密钥并轮换已泄漏凭据。",
                        evidence=[f"{bundle.rel(f)}:{shits[0][0]}"],
                        track="static_056",
                    )
                )

    # 7. Universal bytecode pollution & official `task_fingerprint.py` + `trajectory_review.py` binding gate (P0, static_056)
    if bundle.task_root.is_dir():
        pyc_rels = [
            bundle.rel(p)
            for p in bundle.files
            if p.is_relative_to(bundle.task_root)
            and ("__pycache__" in p.parts or p.suffix.lower() in {".pyc", ".pyo"})
        ]
        if pyc_rels:
            findings.append(
                GateFinding(
                    gate="G1_056_delta",
                    check_id="QA17",
                    rule="harbor_format",
                    severity="P0",
                    title=f"workspace/harbor_task 混入 Python 字节码缓存文件 ({len(pyc_rels)} 个)，污染官方四项指纹",
                    reason=(
                        f"检测到 `{pyc_rels[0]}` 等字节码缓存；官方 `task_fingerprint.py` 会将 `environment/` 与 `tests/` 下"
                        "的 `.pyc` 一并计入四项指纹，导致提交包哈希与 `run_summary.json` 失配并违反洁净源码交付要求。"
                    ),
                    remediation="彻底删除所有 `__pycache__/` 与 `*.pyc`，校验脚本统一加 `PYTHONDONTWRITEBYTECODE=1 python3 -B`。",
                    evidence=[f"{r}:1" for r in pyc_rels[:5]],
                    track="static_056",
                )
            )

        uqa_scripts = Path(__file__).resolve().parents[1] / "vendor" / "official" / "unified_qa_v0.5.0" / "scripts"
        if uqa_scripts.is_dir():
            import sys as _sys

            if str(uqa_scripts) not in _sys.path:
                _sys.path.insert(0, str(uqa_scripts))
            try:
                import task_fingerprint as _otf  # type: ignore[import-not-found]
                import trajectory_review as _otr  # type: ignore[import-not-found]

                fp_data = _otf.collect(bundle.task_root)
                bindings, binding_errors = _otr.summary_bindings(bundle.source_root, bundle.rel_files)
                for berr in binding_errors:
                    findings.append(
                        GateFinding(
                            gate="G1_056_delta",
                            check_id="QA21",
                            rule="artifact_binding",
                            severity="P0",
                            title="官方 trajectory_review 解析 run_summary.json 绑定出错",
                            reason=f"官方 `trajectory_review.summary_bindings` 报错: {berr}",
                            remediation="修复 `expert_evidence/run_summary.json` 中的 `task_binding` 结构使其符合官方 schema。",
                            evidence=["expert_evidence/run_summary.json:1"],
                            track="static_056",
                        )
                    )
                traj_paths = _otr.source_paths(bundle.rel_files)
                ref_traj = traj_paths[0] if traj_paths else "expert_evidence/trajectory.json"
                mismatched_ev: list[str] = []
                mismatched_desc: list[str] = []
                for b in bindings:
                    chk = _otf.check_binding(bundle.source_root, fp_data, ref_traj, b.get("binding"), None)
                    if chk.get("status") == "fail":
                        ev_str = str(b.get("evidence") or "expert_evidence/run_summary.json")
                        ev_file = ev_str.partition("#")[0]
                        mismatched_ev.append(f"{ev_file}:1")
                        rec_sha = str((b.get("binding") or {}).get("task_content_sha256") or "")[:16]
                        mismatched_desc.append(f"{ev_str} (登记={rec_sha}…, basis={chk.get('basis')})")
                if mismatched_desc:
                    cur_sha = str(fp_data.get("task_content_sha256") or "")
                    findings.append(
                        GateFinding(
                            gate="G1_056_delta",
                            check_id="QA21",
                            rule="artifact_binding",
                            severity="P0",
                            title="run_summary.json 四项题包指纹与当前包官方实算值不一致 (`task_hash_mismatch`)",
                            reason=(
                                f"官方 `task_fingerprint.py` 实算当前四项指纹为 `{cur_sha}` ({fp_data.get('file_count')} 文件)，"
                                f"但 `{'; '.join(mismatched_desc)}` 校验返回 `fail`（含顶层与 `agent_execution[i].task_binding` 逐项核对）。"
                            ),
                            remediation=(
                                "在无 `__pycache__` 的洁净工作树上运行官方 `task_fingerprint.py`，同步刷新 `run_summary.json` "
                                "顶层 `task_binding` 及所有 `agent_execution[i].task_binding` 的 `task_content_sha256`。"
                            ),
                            evidence=list(dict.fromkeys(mismatched_ev))[:6],
                            track="static_056",
                        )
                    )
            except Exception:
                pass

    return findings
