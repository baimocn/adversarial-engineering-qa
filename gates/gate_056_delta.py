#!/usr/bin/env python3
"""Gate 1 (0.5.0 -> 0.5.6 Delta Gate):
Targets real rejections observed in 0.5.6-current.1 platform reviews:
1. Dual reward files (reward.json + reward.txt) coexisting in any directory (including historical
   expert_evidence / optimization_evidence) with mismatch > 1e-12, non-finite values, or multi-file
   formal verifier emission.
2. Waiver prerequisite backfire: claiming `historical_calibration_source_gap` or `historical_reward_format`
   when formal protocol / anchors changed or without valid grounds.
3. Adopted method provenance binding: when `adopted_method_id != paper_faithful`, require valid
   `adopted_method/provenance.json`.
4. Offline dependency closure & apt repository `InRelease` signature integrity.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import re

from common import GateFinding, TaskBundle, find_regex_lines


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
            if diff > 1e-12:
                is_historical_rounding = (
                    any(tag in rel_j for tag in ("historical", "repair", "nop_trial")) and diff <= 1e-5
                )
                findings.append(
                    GateFinding(
                        gate="G1_056_delta",
                        check_id="H04",
                        rule="reward_protocol",
                        severity="P1" if is_historical_rounding else "P0",
                        title="同目录双 reward 文件数值不一致（0.5.6 唯一主分审计项）",
                        reason=(
                            f"目录 {bundle.rel(dpath)} 下同时存在 reward.json ({j_val!r}) 与 "
                            f"reward.txt ({t_val!r})，绝对差 {diff:.3e} > 1e-12。"
                            "0.5.6 规范对选定运行与证据归档核查主分唯一性。"
                        ),
                        remediation="核实真实主分来源，移除冗余失效侧文件或确保仅保留单一正式奖励文件（严禁伪造未运行分数）。",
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
            # Strip triple-quoted Python docstrings to avoid flagging historical comments
            cleaned = re.sub(r'"""[\s\S]*?"""|\'\'\'[\s\S]*?\'\'\'', lambda m: "\n" * m.group(0).count("\n"), txt)
            lines = cleaned.splitlines()
            for idx, raw_line in enumerate(lines, start=1):
                s = raw_line.strip()
                if not s or s.startswith("#"):
                    continue
                # Ignore stale-file cleanup neighborhoods (rm -f / unlink / remove / clean_stale)
                window = "\n".join(lines[max(0, idx - 3) : min(len(lines), idx + 5)])
                if re.search(r"\brm\s+-f|\bos\.remove\b|\bunlink\s*\(|clean_stale", window):
                    continue
                if "reward.json" in s:
                    writes_json.append(f"{rel_tf}:{idx}")
                if "reward.txt" in s:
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
                        "tests/ 可执行评测脚本中同时检测到对 reward.json 与 reward.txt 的非清理引用；"
                        "现行标准要求每次执行只允许产出一种正式奖励文件（推荐单键值 reward.json）。"
                    ),
                    remediation="统一 tests/ 仅写出单一正式奖励文件（推荐 /logs/verifier/reward.json），仅在启动清理阶段删除旧文件。",
                    evidence=writes_json[:2] + writes_txt[:2],
                )
            )

    # 2. Waiver prerequisite backfire check (`historical_calibration_source_gap` / `historical_reward_format`)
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

    # 4. Offline apt repository InRelease / GPG integrity check
    for df in bundle.files:
        if df.name != "Dockerfile" and not df.name.endswith(".Dockerfile"):
            continue
        txt = bundle.read_text_safe(df)
        if not txt:
            continue
        rel_df = bundle.rel(df)
        local_apt_hits = find_regex_lines(txt, r"deb\s+(\[[^\]]*\]\s+)?file:")
        if local_apt_hits:
            has_inrelease = any(p.name in {"InRelease", "Release.gpg"} for p in bundle.files)
            has_trusted_flag = any("trusted=yes" in snip or "Acquire::AllowInsecureRepositories" in snip for _, snip in find_regex_lines(txt, r"trusted=yes|AllowInsecureRepositories"))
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
                        remediation="为离线 apt 仓库补齐完整 Release/InRelease 索引或改用 dpkg -i / apt 本地归档标准安装方式。",
                        evidence=[f"{rel_df}:{local_apt_hits[0][0]}"],
                    )
                )

    return findings
