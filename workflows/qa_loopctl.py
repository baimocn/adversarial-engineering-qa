#!/usr/bin/env python3
"""Multi-Package Batch Gate Runner & Single-Package Self-Check Convergence Loop Controller.

Subcommands:
  1. `batch` — Run L0+L1 deterministic gates concurrently across multiple packages and emit dashboard.
  2. `loop-init` — Initialize a local pre-submission self-check convergence loop for a package directory/zip.
  3. `loop-step` — Run a new QA round, compare against prior round (delta regressions vs resolved),
     and evaluate convergence (`P0 == 0` and `new_regressions == 0`).
"""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Any

SKILL_ROOT = Path(__file__).resolve().parents[1]
GATES_DIR = SKILL_ROOT / "gates"
if str(GATES_DIR) not in sys.path:
    sys.path.insert(0, str(GATES_DIR))

from common import atomic_write_json
from run_all_gates import audit_single_bundle


def _worker(args_tuple: tuple[str, str, bool]) -> dict[str, Any]:
    pkg_str, out_str, keep = args_tuple
    return audit_single_bundle(Path(pkg_str), Path(out_str), keep_prepared=keep)


def cmd_batch(args: argparse.Namespace) -> int:
    out_root = args.out_dir.expanduser().resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    tasks = [
        (str(p.expanduser().resolve()), str(out_root / p.stem), bool(args.keep_prepared))
        for p in args.packages
    ]
    workers = min(args.jobs, max(1, len(tasks)))
    with ProcessPoolExecutor(max_workers=workers) as pool:
        reports = list(pool.map(_worker, tasks))

    md = [
        "# AutoResearch 多题包 L0+L1 硬闸门批处理看板",
        "",
        "| 题包 | 闸门结论 | P0 阻断 | P1 高危 | P2 建议 | 报告路径 |",
        "| :--- | :--- | :---: | :---: | :---: | :--- |",
    ]
    any_p0 = False
    summary_rows = []
    for rep in reports:
        c = rep["severity_counts"]
        if c["P0"] > 0:
            any_p0 = True
        rpath = out_root / Path(rep["input_path"]).stem / "qa_gate_report.md"
        md.append(
            f"| `{rep['bundle_name']}` | **{rep['gate_verdict']}** | {c['P0']} | {c['P1']} | {c['P2']} | `{rpath}` |"
        )
        summary_rows.append(
            {
                "bundle_name": rep["bundle_name"],
                "gate_verdict": rep["gate_verdict"],
                "severity_counts": c,
                "report_json": str(rpath.with_suffix(".json")),
            }
        )

    dash_md = out_root / "batch_gate_dashboard.md"
    dash_json = out_root / "batch_gate_dashboard.json"
    dash_md.write_text("\n".join(md) + "\n", encoding="utf-8")
    atomic_write_json(dash_json, {"generated_at": datetime.now(timezone.utc).isoformat(), "packages": summary_rows})
    print(json.dumps({"dashboard_md": str(dash_md), "packages": summary_rows}, ensure_ascii=False))
    return 1 if any_p0 else 0


def _finding_sig(f: dict[str, Any]) -> str:
    """Line-number-invariant finding signature so deleting/inserting lines above an existing warning
    never creates a false-positive regression; multiset Counter tracks genuine duplicate additions."""
    ev0 = str((f.get("evidence") or [""])[0])
    ev_file = ev0.split(":", 1)[0]
    return f"{f.get('gate')}|{f.get('check_id')}|{f.get('rule')}|{f.get('title')}|{ev_file}"


def cmd_loop_init(args: argparse.Namespace) -> int:
    state_dir = args.state_dir.expanduser().resolve()
    state_dir.mkdir(parents=True, exist_ok=True)
    state = {
        "schema_version": "4.0.0",
        "target": str(args.target.expanduser().resolve()),
        "max_rounds": args.max_rounds,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "converged": False,
        "rounds": [],
    }
    atomic_write_json(state_dir / "loop_state.json", state)
    print(json.dumps({"status": "initialized", "state_file": str(state_dir / "loop_state.json")}, ensure_ascii=False))
    return 0


def cmd_loop_step(args: argparse.Namespace) -> int:
    state_file = args.state_dir.expanduser().resolve() / "loop_state.json"
    if not state_file.is_file():
        raise SystemExit(f"未找到 loop_state.json，请先执行 loop-init: {state_file}")
    state = json.loads(state_file.read_text(encoding="utf-8"))
    target = Path(args.target).expanduser().resolve() if args.target else Path(state["target"])
    round_num = len(state["rounds"]) + 1
    round_dir = state_file.parent / f"round_{round_num:02d}"

    rep = audit_single_bundle(target, round_dir, keep_prepared=args.keep_prepared)
    curr_list = rep["findings"]
    curr_counts = Counter(_finding_sig(f) for f in curr_list)
    curr_by_sig: dict[str, dict[str, Any]] = {}
    for f in curr_list:
        curr_by_sig.setdefault(_finding_sig(f), f)

    prev_counts: Counter[str] = Counter()
    if state["rounds"]:
        prev_rep_path = Path(state["rounds"][-1]["report_json"])
        if prev_rep_path.is_file():
            prev_rep = json.loads(prev_rep_path.read_text(encoding="utf-8"))
            prev_counts = Counter(_finding_sig(f) for f in prev_rep.get("findings", []))

    added_counts = curr_counts - prev_counts if state["rounds"] else Counter()
    resolved_counts = prev_counts - curr_counts if state["rounds"] else Counter()
    new_regressions = [curr_by_sig[s] for s in sorted(added_counts)]
    resolved = sorted(resolved_counts.elements())
    converged = rep["severity_counts"]["P0"] == 0 and (not args.strict_p1 or rep["severity_counts"]["P1"] == 0) and len(new_regressions) == 0

    round_entry = {
        "round": round_num,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "target": str(target),
        "bundle_sha256": rep.get("bundle_sha256"),
        "verdict": rep["gate_verdict"],
        "counts": rep["severity_counts"],
        "new_regression_count": len(new_regressions),
        "resolved_count": len(resolved),
        "converged": converged,
        "report_json": str(round_dir / "qa_gate_report.json"),
        "report_md": str(round_dir / "qa_gate_report.md"),
    }
    state["rounds"].append(round_entry)
    state["converged"] = converged
    atomic_write_json(state_file, state)

    print(
        json.dumps(
            {
                **round_entry,
                "new_regressions": [r["title"] for r in new_regressions],
            },
            ensure_ascii=False,
        )
    )
    return 0 if converged else 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_batch = sub.add_parser("batch", help="Run L0+L1 gates across multiple packages in parallel")
    p_batch.add_argument("packages", nargs="+", type=Path)
    p_batch.add_argument("--out-dir", type=Path, required=True)
    p_batch.add_argument("--jobs", type=int, default=4)
    p_batch.add_argument("--keep-prepared", action="store_true")
    p_batch.set_defaults(func=cmd_batch)

    p_init = sub.add_parser("loop-init", help="Initialize single-package pre-submit convergence loop")
    p_init.add_argument("target", type=Path)
    p_init.add_argument("--state-dir", type=Path, required=True)
    p_init.add_argument("--max-rounds", type=int, default=5)
    p_init.set_defaults(func=cmd_loop_init)

    p_step = sub.add_parser("loop-step", help="Execute next convergence QA round and check delta regressions")
    p_step.add_argument("--state-dir", type=Path, required=True)
    p_step.add_argument("--target", type=Path, help="Optional updated zip/dir path for this round")
    p_step.add_argument("--strict-p1", action="store_true", help="Require P1==0 in addition to P0==0 to converge")
    p_step.add_argument("--keep-prepared", action="store_true")
    p_step.set_defaults(func=cmd_loop_step)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
