#!/usr/bin/env python3
"""Unified L0 + L1 Dual-Track Gate Runner for AutoResearch Task Bundles (v4.3).

Outputs separated verdicts for:
- `static_056`: Official 0.5.6-current.1 L0 + Project Required rules (`G01`/`G03`/`B-C03`/`B-C04`).
- `rollout_rev689`: Innerfield build & Linux 5.4 rollout readiness (`rev 689` / ICM).

Usage:
  python3 gates/run_all_gates.py <task_zip_or_dir> [--out-dir <dir>] [--keep-prepared]
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import sys
import tempfile
from typing import Any

THIS_DIR = Path(__file__).resolve().parent
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from common import GateFinding, atomic_write_json, load_bundle, sha256_file
from gate_056_delta import run_gate_056_delta
from gate_contract_surface import run_gate_contract_surface
from gate_fault_attribution import run_gate_fault_attribution
from gate_l0_official import run_l0_official
from gate_replica_sync import run_gate_replica_sync
from gate_rollout_rev689 import run_gate_rollout_rev689


def _verdict_for_counts(counts: dict[str, int]) -> str:
    if counts.get("P0", 0) > 0:
        return "FAIL_BLOCKING"
    if counts.get("P1", 0) > 0:
        return "WARN_HIGH_RISK"
    return "PASS_DETERMINISTIC_GATES"


def render_markdown(report: dict[str, Any]) -> str:
    counts = report["severity_counts"]
    s056 = report["static_056_counts"]
    r689 = report["rollout_rev689_counts"]
    lines = [
        f"# AutoResearch 深度质检硬闸门报告 — `{report['bundle_name']}`",
        "",
        f"- **综合结论**: **{report['gate_verdict']}**（总计 `P0={counts['P0']}` | `P1={counts['P1']}` | `P2={counts['P2']}`）",
        f"- **轨道一 · 0.5.6 静态验收 (`static_056`)**: **{report['static_056_verdict']}** (`P0={s056['P0']}` | `P1={s056['P1']}` | `P2={s056['P2']}`)",
        f"- **轨道二 · 内场构建与 Linux 5.4 终检 (`rollout_rev689`)**: **{report['rollout_rev689_verdict']}** (`P0={r689['P0']}` | `P1={r689['P1']}` | `P2={r689['P2']}`)",
        f"- **输入路径**: `{report['input_path']}`",
        f"- **SHA-256**: `{report.get('bundle_sha256') or 'directory-input'}`",
        f"- **待进入 L2 分域对抗精审的拒绝分支数**: `{len(report.get('contract_surface', {}).get('verifier_rejection_branches', []))}`",
        "",
    ]

    static_list = [f for f in report["findings"] if f.get("track", "static_056") == "static_056"]
    rollout_list = [f for f in report["findings"] if f.get("track") == "rollout_rev689"]

    for sec_title, items in [
        ("## 轨道一：0.5.6 静态验收必检隐患 (`static_056`)", static_list),
        ("## 轨道二：内场构建与 Linux 5.4 终检预警 (`rollout_rev689`)", rollout_list),
    ]:
        lines.append(sec_title)
        lines.append("")
        if not items:
            lines.append("> 本轨道 0 项确定性告警。")
            lines.append("")
            continue
        for idx, f in enumerate(items, start=1):
            ev = "；".join(f"`{e}`" for e in f.get("evidence", [])) or "见包根目录"
            lines.extend(
                [
                    f"### {idx}. [{f['severity']}][{f['gate']}][{f['check_id']} / {f['rule']}] {f['title']}",
                    f"- **原因**: {f['reason']}",
                    f"- **最小可行面修复建议**: {f['remediation']}",
                    f"- **定位证据**: {ev}",
                    "",
                ]
            )
    return "\n".join(lines) + "\n"


def audit_single_bundle(input_path: Path, out_dir: Path, keep_prepared: bool = False) -> dict[str, Any]:
    input_path = input_path.expanduser().resolve()
    out_dir = out_dir.expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    temp_work = tempfile.TemporaryDirectory(prefix="ar_qa_l0_")
    work_dir = Path(temp_work.name) if not keep_prepared else (out_dir / "_work")

    bundle = None
    try:
        l0_findings, l0_meta, prepared_root = run_l0_official(input_path, work_dir)
        bundle = load_bundle(input_path, prepared_source_root=prepared_root)

        g1 = run_gate_056_delta(bundle)
        g2, contract_surface = run_gate_contract_surface(bundle)
        g3 = run_gate_fault_attribution(bundle)
        g4 = run_gate_rollout_rev689(bundle)
        g5 = run_gate_replica_sync(bundle)

        all_findings: list[GateFinding] = [*l0_findings, *g1, *g2, *g3, *g4, *g5]
        sev_rank = {"P0": 0, "P1": 1, "P2": 2}
        track_rank = {"static_056": 0, "rollout_rev689": 1}
        all_findings.sort(key=lambda x: (track_rank.get(x.track, 9), sev_rank.get(x.severity, 9), x.gate, x.check_id))

        counts = {"P0": 0, "P1": 0, "P2": 0}
        s056_counts = {"P0": 0, "P1": 0, "P2": 0}
        r689_counts = {"P0": 0, "P1": 0, "P2": 0}
        for f in all_findings:
            counts[f.severity] = counts.get(f.severity, 0) + 1
            if f.track == "rollout_rev689":
                r689_counts[f.severity] = r689_counts.get(f.severity, 0) + 1
            else:
                s056_counts[f.severity] = s056_counts.get(f.severity, 0) + 1

        report: dict[str, Any] = {
            "schema_version": "4.3.0",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "bundle_name": input_path.name,
            "input_path": str(input_path),
            "bundle_sha256": sha256_file(input_path) if input_path.is_file() else None,
            "gate_verdict": _verdict_for_counts(counts),
            "severity_counts": counts,
            "static_056_verdict": _verdict_for_counts(s056_counts),
            "static_056_counts": s056_counts,
            "rollout_rev689_verdict": _verdict_for_counts(r689_counts),
            "rollout_rev689_counts": r689_counts,
            "l0_official_meta": l0_meta,
            "findings": [f.to_dict() for f in all_findings],
            "static_056_findings": [f.to_dict() for f in all_findings if f.track != "rollout_rev689"],
            "rollout_rev689_findings": [f.to_dict() for f in all_findings if f.track == "rollout_rev689"],
            "contract_surface": contract_surface,
        }
        if keep_prepared and prepared_root is not None:
            report["prepared_source_root"] = str(prepared_root)

        atomic_write_json(out_dir / "qa_gate_report.json", report)
        atomic_write_json(out_dir / "contract_surface.json", contract_surface)
        (out_dir / "qa_gate_report.md").write_text(render_markdown(report), encoding="utf-8")
        return report
    finally:
        if bundle is not None:
            bundle.cleanup()
        temp_work.cleanup()
        if not keep_prepared and (out_dir / "_work").exists():
            shutil.rmtree(out_dir / "_work", ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path, help="Path to submission .zip/.tar* or unpacked directory")
    parser.add_argument("--out-dir", type=Path, required=True, help="Directory to write qa_gate_report.{json,md}")
    parser.add_argument(
        "--keep-prepared",
        action="store_true",
        help="Keep unpacked source_root under <out-dir>/_work for subsequent L2 strong-model reading",
    )
    args = parser.parse_args(argv)

    rep = audit_single_bundle(args.bundle, args.out_dir, keep_prepared=args.keep_prepared)
    summary = {
        "bundle": rep["bundle_name"],
        "verdict": rep["gate_verdict"],
        "counts": rep["severity_counts"],
        "static_056_verdict": rep["static_056_verdict"],
        "static_056_counts": rep["static_056_counts"],
        "rollout_rev689_verdict": rep["rollout_rev689_verdict"],
        "rollout_rev689_counts": rep["rollout_rev689_counts"],
        "report_json": str((args.out_dir / "qa_gate_report.json").resolve()),
        "report_md": str((args.out_dir / "qa_gate_report.md").resolve()),
    }
    if rep.get("prepared_source_root"):
        summary["prepared_source_root"] = rep["prepared_source_root"]
    print(json.dumps(summary, ensure_ascii=False))
    return 1 if rep["severity_counts"]["P0"] > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())
