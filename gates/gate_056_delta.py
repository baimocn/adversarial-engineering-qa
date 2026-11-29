#!/usr/bin/env python3
"""Gate 1 (0.5.0 -> 0.5.6 Delta & Dependency Closure Gate, v4.1):
Targets real rejections observed in 0.5.6-current.1 platform reviews:
1. Dual reward files (`reward.json` + `reward.txt`) coexisting in ANY directory (even equal values
   trigger `historical.reward.dual_output` warning; mismatch > 1e-12 triggers P0/P1), AND real
   dual-write detection in `tests/` executable scripts (never flagging `re.compile` anti-cheat lists!).
2. Waiver prerequisite backfire: claiming `historical_calibration_source_gap` / `historical_reward_format`.
3. Adopted method provenance binding: `adopted_method_id != paper_faithful` requires `provenance.json`.
4. Full dependency lock & offline closure audit:
   - PEP-503 normalized `requirements*.txt` vs `constraints*.txt` exact pin conflict detection (0340-v31);
   - Offline `file:` apt repo `InRelease` + `debs/Packages` vs Dockerfile `apt-get install pkg=ver` matching (0340-v31);
   - Third-party PPA (`add-apt-repository ppa:` / `ppa.launchpad.net` — B-C03), `chmod 777`, `curl | sh`,
     unpinned `FROM` digest advisory, and leaked secret/credential scanning.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import re

from common import GateFinding, TaskBundle, find_regex_lines, strip_python_docstrings_and_comments


def _norm_pep503(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name.strip()).lower()


def _parse_pip_exact_pins(text: str) -> dict[str, tuple[str, int]]:
    """Return {normalized_pkg: (exact_version, line_no)} for `pkg==ver` pins."""
    pins: dict[str, tuple[str, int]] = {}
    for idx, raw in enumerate(text.splitlines(), start=1):
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        # Strip environment markers (`; python_version < ...`) and hashes (`--hash=...`)
        main_part = line.split(";", 1)[0].split("--", 1)[0].strip()
        m = re.match(r"^([A-Za-z0-9_.-]+)(?:\[[^\]]+\])?\s*==\s*([A-Za-z0-9_.+!-]+)$", main_part)
        if m:
            pins[_norm_pep503(m.group(1))] = (m.group(2), idx)
    return pins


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
    """Return True only when executable code actually writes/outputs `fname`, not regex/cleanup/read."""
    if fname not in line:
        return False
    # Ignore regex patterns / anti-cheat forbidden lists / stale cleanup
    if re.search(r"re\.compile\s*\(|FORBIDDEN_|blacklist|forbidden", line, re.IGNORECASE):
        return False
    if re.search(r"\brm\s+-f|\bos\.remove\b|\bunlink\s*\(|clean_stale|FORBIDDEN_SOURCE_PATTERNS", window):
        return False
    # Require explicit write/output context in line or surrounding 3-line window
    write_ctx = (
        r"\bopen\s*\([^)]*['\"][wa]|write_text|write_bytes|_atomic_write|atomic_write|json\.dump"
        r"|>\s*[^\s]*reward\.(?:json|txt)|\btee\b|\becho\b.*>\s*|printf\b.*>\s*|shutil\.move|os\.replace"
    )
    return bool(re.search(write_ctx, window))


def _check_pip_req_constraint_conflicts(bundle: TaskBundle) -> list[GateFinding]:
    findings: list[GateFinding] = []
    # Group requirements*.txt and constraints*.txt by parent directory inside workspace/harbor_task
    by_dir: dict[Path, tuple[list[Path], list[Path]]] = {}
    if not bundle.task_root.is_dir():
        return findings
    for p in sorted(bundle.task_root.rglob("*.txt")):
        if "paper_reproduction" in p.parts:
            continue
        lname = p.name.lower()
        if lname.startswith("req") and "constraint" not in lname:
            by_dir.setdefault(p.parent, ([], []))[0].append(p)
        elif "constraint" in lname:
            by_dir.setdefault(p.parent, ([], []))[1].append(p)

    for dpath, (req_files, con_files) in sorted(by_dir.items()):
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
                                check_id="H03",
                                rule="dependency_lock",
                                severity="P0",
                                title=f"pip 依赖版本冲突：{pkg} 在 requirements 与 constraints 中钉版不一致",
                                reason=(
                                    f"{bundle.rel(rf)}:{rln} 要求 `{pkg}=={rver}`，但同目录约束文件 "
                                    f"{bundle.rel(cf)}:{cln} 限制 `{pkg}=={cver}`；"
                                    "pip 同时传 `-r` 与 `-c` 将必然触发 ResolutionImpossible 构建失败。"
                                ),
                                remediation=f"统一 {bundle.rel(rf)} 与 {bundle.rel(cf)} 中 `{pkg}` 的精确版本号。",
                                evidence=[f"{bundle.rel(rf)}:{rln}", f"{bundle.rel(cf)}:{cln}"],
                            )
                        )
    return findings


def _check_offline_deb_packages_match(bundle: TaskBundle, df: Path, df_text: str) -> list[GateFinding]:
    """When Dockerfile uses offline `file:` deb repo, check every pinned `pkg=ver` exists in `Packages`."""
    findings: list[GateFinding] = []
    pkg_indices = [p for p in bundle.files if p.name == "Packages" and p.parent.name.lower() in {"debs", "deb", "apt", "offline_debs", "apt-repo", "repo"}]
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

    # Join Dockerfile backslash continuations preserving start line numbers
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
            # Extract pkg=version pins (exclude ENV vars like DEBIAN_FRONTEND=noninteractive or flags --foo=bar)
            for m in re.finditer(r"(?<![A-Za-z0-9_./-])([a-z0-9][a-z0-9+.-]*)=([0-9][A-Za-z0-9.+:~-]*)", logical):
                pkg, ver = m.group(1), m.group(2)
                if pkg in available and ver not in available[pkg]:
                    findings.append(
                        GateFinding(
                            gate="G1_056_delta",
                            check_id="H03",
                            rule="dependency_lock",
                            severity="P0",
                            title=f"离线 APT 钉版失配：Dockerfile 要求 {pkg}={ver} 但本地 Packages 索引缺失该版本",
                            reason=(
                                f"{rel_df}:{start_ln} 要求安装 `{pkg}={ver}`，但包内离线索引 `Packages` 仅提供 "
                                f"`{sorted(available[pkg])}`；断网构建将直接报 Version not found。"
                            ),
                            remediation=f"将 {rel_df}:{start_ln} 的 `{pkg}` 版本对齐离线 Packages 索引，或补入对应 `.deb` 并重建索引。",
                            evidence=[f"{rel_df}:{start_ln}"],
                        )
                    )
        logical = ""
    return findings


def run_gate_056_delta(bundle: TaskBundle) -> list[GateFinding]:
    findings: list[GateFinding] = []

    # 1. Scan ALL directories in bundle for reward.json / reward.txt (including historical archives)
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
            if j_err:
                findings.append(
                    GateFinding(
                        gate="G1_056_delta",
                        check_id="F07",
                        rule="reward_protocol",
                        severity="P0",
                        title="reward.json 数值或结构非法",
                        reason=f"{rel_j} 存在协议缺陷：{j_err}",
                        remediation="确保所有正式运行与归档快照中的 reward.json 为合法有限数值对象。",
                        evidence=[f"{rel_j}:1"],
                    )
                )
            elif len(j_keys) > 1 and "workspace/" in rel_j:
                findings.append(
                    GateFinding(
                        gate="G1_056_delta",
                        check_id="F07",
                        rule="reward_protocol",
                        severity="P1",
                        title="workspace 内 reward.json 含多余顶层字段",
                        reason=f"{rel_j} 含多个顶层键 {j_keys}，《返修指引 rev 689》要求严格单键值 {{\"reward\": value}}。",
                        remediation="将评测脚本与产物中的 reward.json 收敛为仅含 'reward' 单一键，其余指标写入独立诊断文件。",
                        evidence=[f"{rel_j}:1"],
                    )
                )

        if rtxt is not None:
            t_val, t_err = _extract_reward_txt_val(rtxt)
            rel_t = bundle.rel(rtxt)
            if t_err:
                findings.append(
                    GateFinding(
                        gate="G1_056_delta",
                        check_id="F07",
                        rule="reward_protocol",
                        severity="P0",
                        title="reward.txt 数值或结构非法",
                        reason=f"{rel_t} 存在协议缺陷：{t_err}",
                        remediation="确保 reward.txt 仅包含单行有限浮点数（如 0.654321）。",
                        evidence=[f"{rel_t}:1"],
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
            if diff > 1e-12:
                findings.append(
                    GateFinding(
                        gate="G1_056_delta",
                        check_id="H04",
                        rule="reward_protocol",
                        severity="P1" if (is_hist and diff <= 1e-5) else "P0",
                        title="同目录双 reward 文件数值不一致（0.5.6 唯一主分审计项）",
                        reason=(
                            f"目录 {bundle.rel(dpath)} 下同时存在 reward.json ({j_val!r}) 与 "
                            f"reward.txt ({t_val!r})，绝对差 {diff:.3e} > 1e-12。"
                        ),
                        remediation="核实真实主分来源，移除冗余失效侧文件或确保仅保留单一正式奖励文件（严禁伪造未运行分数）。",
                        evidence=[f"{rel_j}:1", f"{rel_t}:1"],
                    )
                )
            else:
                # Even equal-value dual files can trigger `historical.reward.dual_output` in 0.5.6!
                findings.append(
                    GateFinding(
                        gate="G1_056_delta",
                        check_id="CS03" if is_hist else "H04",
                        rule="reward_protocol",
                        severity="P1" if is_hist else "P0",
                        title="同目录并存 reward.json 与 reward.txt（双正式落点风险）",
                        reason=(
                            f"目录 {bundle.rel(dpath)} 同时包含 reward.json 与 reward.txt（虽数值一致），"
                            "0.5.6-current.1 已多次以 `historical.reward.dual_output` / 唯一正式落点为由判 CS03/H04 不通过。"
                        ),
                        remediation="保留唯一正式落点（推荐 reward.json），移除同目录冗余的 reward.txt。",
                        evidence=[f"{rel_j}:1", f"{rel_t}:1"],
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
                        "现行标准要求每次执行只允许产出一种正式奖励文件（推荐单键值 reward.json）。"
                    ),
                    remediation="统一 tests/ 仅写出单一正式奖励文件（推荐 /logs/verifier/reward.json），仅在启动清理阶段删除旧文件。",
                    evidence=writes_json[:2] + writes_txt[:2],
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
                title="检测到历史豁免枚举声明（0.5.6 严审豁免前置条件反噬风险）",
                reason=(
                    "包内声明了 historical_calibration_source_gap 或 historical_reward_format。"
                    "在 0.5.6-current.1 中无默认历史豁免，且一旦当前评测协议/锚点发生过调整，旧豁免前置条件直接失效反判 CS03/A03 不通过。"
                ),
                remediation="核验当前协议与已交校准轨迹是否 100% 同协议绑定；若已有现行协议实跑证据，请移除过时的历史豁免申辩字段。",
                evidence=waiver_hits[:5],
            )
        )

    # 3. Adopted method provenance binding (`adopted_method_id != paper_faithful`)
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
                        check_id="B-C01",
                        rule="artifact_binding",
                        severity="P0",
                        title="非 paper_faithful 采用方法缺失 provenance.json",
                        reason=(
                            f"补充材料声明 adopted_method_id={adopted_id!r} (!= 'paper_faithful')，"
                            "但未找到 adopted_method/provenance.json 溯源绑定文件。"
                        ),
                        remediation="补充 adopted_method/provenance.json，如实绑定采用方法的来源轮次、代码哈希与验证证据。",
                        evidence=[adopted_ev or bundle.rel(sdir)],
                    )
                )

    # 4. Python requirements vs constraints exact-pin conflict detection
    findings.extend(_check_pip_req_constraint_conflicts(bundle))

    # 5. Dockerfile offline APT integrity, third-party PPA, chmod 777, curl|sh, secrets
    for df in bundle.files:
        if df.name != "Dockerfile" and not df.name.endswith(".Dockerfile"):
            continue
        txt = bundle.read_text_safe(df)
        if not txt:
            continue
        rel_df = bundle.rel(df)

        local_apt_hits = [h for h in find_regex_lines(txt, r"deb\s+(\[[^\]]*\]\s+)?file:") if not h[1].startswith("#")]
        if local_apt_hits:
            has_inrelease = any(p.name in {"InRelease", "Release.gpg"} for p in bundle.files)
            has_trusted_flag = any(
                "trusted=yes" in snip or "Acquire::AllowInsecureRepositories" in snip
                for _, snip in find_regex_lines(txt, r"trusted=yes|AllowInsecureRepositories")
                if not snip.startswith("#")
            )
            if not has_inrelease and not has_trusted_flag:
                findings.append(
                    GateFinding(
                        gate="G1_056_delta",
                        check_id="QA15",
                        rule="dependency_lock",
                        severity="P0",
                        title="本地 file: apt 源缺少 InRelease 签名或显式离线信任配置",
                        reason=(
                            f"{rel_df} 配置了本地 file: apt 源，但包内未检出 InRelease/Release.gpg 签名文件，"
                            "也未声明受控本地源离线校验参数，构建期 apt update 将直接报错中断。"
                        ),
                        remediation="为离线 apt 仓库补齐完整 Release/InRelease 索引或改用受控本地离线源参数。",
                        evidence=[f"{rel_df}:{local_apt_hits[0][0]}"],
                    )
                )
            findings.extend(_check_offline_deb_packages_match(bundle, df, txt))

        # Third-party PPA (B-C03 / third_party_source)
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
                    title="Dockerfile 引入了未经批准的第三方 PPA 源",
                    reason=f"{rel_df}:{ppa_hits[0][0]} 使用了第三方 PPA (`{ppa_hits[0][1]}`)，违反平台官方包源延续必需规则。",
                    remediation="移除第三方 PPA，改用官方发行版源或已批准的离线依赖闭包。",
                    evidence=[f"{rel_df}:{ppa_hits[0][0]}"],
                )
            )

        # chmod 777 & curl|sh & credential ARG/ENV
        c777 = [h for h in find_regex_lines(txt, r"\bchmod\b.*\b0?777\b") if not h[1].startswith("#")]
        if c777:
            findings.append(
                GateFinding(
                    gate="G1_056_delta",
                    check_id="H03",
                    rule="harbor_format",
                    severity="P1",
                    title="Dockerfile 使用 chmod 777 粗放赋权（安全与构建规范预警）",
                    reason=f"{rel_df}:{c777[0][0]} 出现 `chmod 777`，内场安全审查要求按实际读写需求精确赋权。",
                    remediation="替换为最小权限（如 `chmod 755` / `chmod 644`）。",
                    evidence=[f"{rel_df}:{c777[0][0]}"],
                )
            )

        pipe_sh = [h for h in find_regex_lines(txt, r"\b(?:curl|wget)\b[^#\n]*\|\s*(?:ba)?sh\b") if not h[1].startswith("#")]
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
                )
            )

    # 6. Secret/credential leak scan in workspace/harbor_task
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
                        reason=f"{bundle.rel(f)}:{shits[0][0]} 匹配高危密钥前缀模式，交付物严禁包含任何凭据。",
                        remediation="立即清除硬编码密钥并轮换已泄漏凭据。",
                        evidence=[f"{bundle.rel(f)}:{shits[0][0]}"],
                    )
                )

    return findings
