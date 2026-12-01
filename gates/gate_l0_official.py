#!/usr/bin/env python3
"""L0 Inner Gate (v4.3): Wraps unmodified official AutoResearch QA engines cleanly.

Changes in v4.3:
- Removes the dead empty-template call to `engineering_review.audit` / `delivery_contract_review.audit`
  (those official modules validate an LLM-filled review draft; passing an empty template always yielded 0 problems).
- Consumes real deterministic `scan_issues` from `audit_format_repair.inventory` and exposes structured
  `l0_facts` (observations summary) for downstream L2 modules.
- Separates `precheck_raw_counts` vs `precheck_active_counts` (post-filtering of obsolete 3.10 rules) so L2
  is never misled by filtered legacy errors.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

from common import GateFinding

SKILL_ROOT = Path(__file__).resolve().parents[1]
UQA_SCRIPTS = SKILL_ROOT / "vendor" / "official" / "unified_qa_v0.5.0" / "scripts"
PRECHECK_SCRIPT = SKILL_ROOT / "vendor" / "official" / "package_precheck_v1.2.1" / "check_package.py"

# Legacy 3.10 precheck codes superseded by 0.5.0/0.5.6 + rev 689 (e.g., docker_image is now forbidden)
SUPERSEDED_PRECHECK_CODES = {
    "CFG_AGENT_IMAGE_PREPARATION",
    "CFG_VERIFIER_IMAGE_PREPARATION",
    "CFG_STORAGE_UNSUPPORTED",
}


def run_l0_official(input_path: Path, work_dir: Path) -> tuple[list[GateFinding], dict[str, Any], Path | None]:
    """Run official unified-qa prepare/format engines + package precheck without mutating input."""
    findings: list[GateFinding] = []
    meta: dict[str, Any] = {
        "official_uqa_version": "0.5.0-current.1",
        "official_precheck_version": "1.2.1",
        "prepared_source_root": None,
        "platform_notes": [],
        "precheck_raw_counts": {},
        "precheck_active_counts": {"ERROR": 0, "WARN": 0, "INFO": 0},
        "precheck_summary": {"ERROR": 0, "WARN": 0, "INFO": 0},
        "l0_facts": {},
    }
    work_dir.mkdir(parents=True, exist_ok=True)
    uqa_out = work_dir / "uqa_prepare"
    pre_out = work_dir / "precheck"

    prepared_source_root: Path | None = None

    # 1. Run official audit_current.py --prepare-only
    no_bytecode_env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    audit_cmd = [
        sys.executable,
        "-B",
        str(UQA_SCRIPTS / "audit_current.py"),
        str(input_path.resolve()),
        "--out-dir",
        str(uqa_out),
        "--prepare-only",
    ]
    proc = subprocess.run(audit_cmd, capture_output=True, text=True, check=False, env=no_bytecode_env)
    obs_path = uqa_out / "inspection" / "observations.json"
    if proc.returncode == 0 and obs_path.is_file():
        obs = json.loads(obs_path.read_text(encoding="utf-8"))
        src_str = obs.get("source_root")
        if src_str and Path(src_str).is_dir():
            prepared_source_root = Path(src_str)
            meta["prepared_source_root"] = str(prepared_source_root)
        meta["platform_notes"] = obs.get("platform_notes", [])
        meta["coverage_counts"] = obs.get("coverage_counts", {})
        meta["source_file_count"] = len(obs.get("source_manifest", []))
        meta["l0_facts"] = {
            "task_root": obs.get("task_root"),
            "source_file_count": meta["source_file_count"],
            "platform_note_codes": [n.get("code") for n in obs.get("platform_notes", []) if isinstance(n, dict)],
        }

        for f in obs.get("findings", []):
            findings.append(
                GateFinding(
                    gate="L0_official_uqa",
                    check_id=str(f.get("check_id") or "QA17"),
                    rule=str(f.get("rule") or "harbor_format"),
                    severity="P0" if f.get("blocking", True) else "P2",
                    title=f"官方静态底座检出项 ({f.get('code', 'STATIC')})",
                    reason=str(f.get("reason") or ""),
                    remediation=str(f.get("remediation") or "按官方 Harbor 与当前交付标准修复。"),
                    evidence=[str(e) for e in f.get("evidence", [])],
                    responsibility=str(f.get("responsibility") or "author"),
                    track="static_056",
                )
            )
    else:
        rep_json = uqa_out / "report.json"
        err_detail = proc.stderr.strip() or proc.stdout.strip()
        if rep_json.is_file():
            try:
                rep_obj = json.loads(rep_json.read_text(encoding="utf-8"))
                issues = rep_obj.get("inspection_issues", [])
                if issues:
                    err_detail = "; ".join(str(i.get("reason", i)) for i in issues)
            except Exception:
                pass
        findings.append(
            GateFinding(
                gate="L0_official_uqa",
                check_id="QA17",
                rule="harbor_format",
                severity="P0",
                title="官方 audit_current 解包或基础清单校验失败",
                reason=f"官方 audit_current.py --prepare-only 未通过: {err_detail}",
                remediation="检查压缩包是否存在非法符号链接、路径越界、重复大小写文件名或损坏归档。",
                evidence=[input_path.name],
                track="static_056",
            )
        )

    # 2. Run official static inventory (`audit_format_repair.inventory`) and surface real scan_issues
    if prepared_source_root is not None:
        inv_code = """
import json, sys
from pathlib import Path
uqa_scripts = Path(sys.argv[1])
root = Path(sys.argv[2])
sys.path.insert(0, str(uqa_scripts))
import audit_format_repair as fmt

scan = fmt.inventory(root, {'deployment_profile': 'unknown', 'delivery_stage': 'source'})
out = {
    'task_root': str(scan.get('task_root') or ''),
    'scan_issues': scan.get('issues', []),
    'has_config': bool(scan.get('config')),
}
print(json.dumps(out, ensure_ascii=False, default=str))
"""
        inv_proc = subprocess.run(
            [sys.executable, "-B", "-c", inv_code, str(UQA_SCRIPTS), str(prepared_source_root)],
            capture_output=True,
            text=True,
            check=False,
            env=no_bytecode_env,
        )
        if inv_proc.returncode == 0 and inv_proc.stdout.strip():
            try:
                inv_data = json.loads(inv_proc.stdout)
                scan_issues = inv_data.get("scan_issues") or []
                meta["l0_facts"]["scan_issue_count"] = len(scan_issues)
                for iss in scan_issues:
                    if isinstance(iss, dict):
                        sev_raw = str(iss.get("severity") or iss.get("level") or "ERROR").upper()
                        sev = "P0" if sev_raw in {"ERROR", "BLOCKING", "P0"} else "P1"
                        findings.append(
                            GateFinding(
                                gate="L0_official_uqa",
                                check_id=str(iss.get("check_id") or iss.get("owner") or iss.get("owner_id") or "QA17"),
                                rule=str(iss.get("rule") or "harbor_format"),
                                severity=sev,
                                title=f"官方静态清单扫描告警 ({iss.get('code', 'INVENTORY')})",
                                reason=str(iss.get("summary") or iss.get("reason") or iss.get("message") or iss),
                                remediation=str(iss.get("remediation") or "按官方 Harbor 目录与配置规范修复。"),
                                evidence=[str(e) for e in (iss.get("evidence") or [])],
                                track="static_056",
                            )
                        )
            except Exception:
                pass

    # 3. Run official check_package.py v1.2.1 (filtering obsolete 3.10 rules AND recounting active totals)
    if PRECHECK_SCRIPT.is_file():
        pre_cmd = [
            sys.executable,
            "-B",
            str(PRECHECK_SCRIPT),
            str((prepared_source_root or input_path).resolve()),
            "--out",
            str(pre_out),
        ]
        subprocess.run(pre_cmd, capture_output=True, text=True, check=False, env=no_bytecode_env)
        pre_json = pre_out / "report.json"
        if pre_json.is_file():
            try:
                pre_obj = json.loads(pre_json.read_text(encoding="utf-8"))
                meta["precheck_raw_counts"] = pre_obj.get("counts", {})
                active_counts = {"ERROR": 0, "WARN": 0, "INFO": 0}
                filtered_codes: list[str] = []
                for item in pre_obj.get("items", pre_obj.get("findings", [])):
                    if not isinstance(item, dict):
                        continue
                    code = str(item.get("code") or "")
                    level = str(item.get("level") or item.get("severity") or "").upper()
                    if code in SUPERSEDED_PRECHECK_CODES:
                        filtered_codes.append(code)
                        continue
                    if level in active_counts:
                        active_counts[level] += 1
                    if level == "ERROR":
                        loc = str(item.get("location") or item.get("path") or "")
                        findings.append(
                            GateFinding(
                                gate="L0_official_precheck",
                                check_id="F01",
                                rule="harbor_format",
                                severity="P0",
                                title=f"官方预检脚本阻断项 [{code}]",
                                reason=str(item.get("message") or item.get("summary") or ""),
                                remediation=str(item.get("suggestion") or item.get("remediation") or "修复预检阻断项。"),
                                evidence=[loc] if loc else [],
                                track="static_056",
                            )
                        )
                meta["precheck_active_counts"] = active_counts
                meta["precheck_filtered_superseded_codes"] = sorted(set(filtered_codes))
                meta["precheck_summary"] = active_counts
            except Exception:
                pass

    return findings, meta, prepared_source_root
