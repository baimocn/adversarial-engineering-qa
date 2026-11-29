#!/usr/bin/env python3
"""L0 Inner Gate: Wraps unmodified official AutoResearch QA engines."""
from __future__ import annotations

import json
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
    """Run official unified-qa prepare/static engines + format precheck without mutating input."""
    findings: list[GateFinding] = []
    meta: dict[str, Any] = {
        "official_uqa_version": "0.5.0-current.1",
        "official_precheck_version": "1.2.1",
        "prepared_source_root": None,
        "platform_notes": [],
        "precheck_summary": {},
    }
    work_dir.mkdir(parents=True, exist_ok=True)
    uqa_out = work_dir / "uqa_prepare"
    pre_out = work_dir / "precheck"

    prepared_source_root: Path | None = None

    # 1. Run official audit_current.py --prepare-only
    audit_cmd = [
        sys.executable,
        str(UQA_SCRIPTS / "audit_current.py"),
        str(input_path.resolve()),
        "--out-dir",
        str(uqa_out),
        "--prepare-only",
    ]
    proc = subprocess.run(audit_cmd, capture_output=True, text=True, check=False)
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
            )
        )

    # 2. Directly invoke official static sub-auditors (engineering_review & delivery_contract_review)
    if prepared_source_root is not None:
        sub_code = """
import json, sys
from pathlib import Path
uqa_scripts = Path(sys.argv[1])
root = Path(sys.argv[2])
sys.path.insert(0, str(uqa_scripts))
import audit_format_repair as fmt
import engineering_review as eng
import delivery_contract_review as dcr

scan = fmt.inventory(root, {'deployment_profile': 'unknown', 'delivery_stage': 'source'})
out = {'scan_issues': scan.get('issues', []), 'problems': []}
for label, mod, extra in [
    ('engineering', eng, {'stage': 'source'}),
    ('delivery_contract', dcr, {}),
]:
    res = mod.audit(root, mod.template(), task_root=scan['task_root'], config=scan['config'], **extra)
    for grp in res.get('checks', []):
        for p in grp.get('problems', []):
            out['problems'].append({'module': label, 'group': grp.get('name'), 'owner_id': grp.get('owner_id'), **p})
print(json.dumps(out, ensure_ascii=False))
"""
        sub_proc = subprocess.run(
            [sys.executable, "-c", sub_code, str(UQA_SCRIPTS), str(prepared_source_root)],
            capture_output=True,
            text=True,
            check=False,
        )
        if sub_proc.returncode == 0 and sub_proc.stdout.strip():
            sub_data = json.loads(sub_proc.stdout)
            meta["sub_audit_problem_count"] = len(sub_data.get("problems", []))
            for prob in sub_data.get("problems", []):
                findings.append(
                    GateFinding(
                        gate="L0_official_uqa",
                        check_id=str(prob.get("owner_id") or "H04"),
                        rule=str(prob.get("rule") or "reward_protocol"),
                        severity="P0",
                        title=f"官方 {prob.get('module')}/{prob.get('group')} 静态协议违规 ({prob.get('code', '')})",
                        reason=str(prob.get("reason") or prob.get("summary") or ""),
                        remediation=str(prob.get("remediation") or "按官方现行四项协议与工程审查标准整改。"),
                        evidence=[str(e) for e in prob.get("evidence", [])],
                    )
                )

    # 3. Run official check_package.py v1.2.1 (filtering obsolete 3.10 rules)
    if PRECHECK_SCRIPT.is_file():
        pre_cmd = [
            sys.executable,
            str(PRECHECK_SCRIPT),
            str((prepared_source_root or input_path).resolve()),
            "--out",
            str(pre_out),
        ]
        subprocess.run(pre_cmd, capture_output=True, text=True, check=False)
        pre_json = pre_out / "report.json"
        if pre_json.is_file():
            try:
                pre_obj = json.loads(pre_json.read_text(encoding="utf-8"))
                meta["precheck_summary"] = pre_obj.get("counts", {})
                for item in pre_obj.get("items", pre_obj.get("findings", [])):
                    if not isinstance(item, dict):
                        continue
                    code = str(item.get("code") or "")
                    level = str(item.get("level") or item.get("severity") or "").upper()
                    if code in SUPERSEDED_PRECHECK_CODES:
                        continue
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
                            )
                        )
            except Exception:
                pass

    return findings, meta, prepared_source_root
