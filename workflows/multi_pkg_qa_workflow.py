# Antigravity Dynamic Workflow: Multi-Package AutoResearch Deep QA (v4.1)
# Executed via `run_workflow(ScriptPath="<QA_SKILL_DIR>/workflows/multi_pkg_qa_workflow.py", Args={...})`

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

WORKSPACE_ROOT = Path(WORKSPACES[0]) if WORKSPACES else Path.cwd()


def resolve_skill_root() -> Path:
    candidates: list[Path] = []
    if isinstance(args, dict) and args.get("skill_dir"):
        candidates.append(Path(str(args["skill_dir"])).expanduser())
    if os.environ.get("AUTORESEARCH_QA_DIR"):
        candidates.append(Path(os.environ["AUTORESEARCH_QA_DIR"]).expanduser())
    if "__file__" in globals():
        candidates.append(Path(__file__).resolve().parents[1])
    for ws in WORKSPACES:
        candidates.append(Path(ws) / ".agents" / "skills" / "adversarial-engineering-qa")
    candidates.extend(
        [
            Path.cwd() / ".agents" / "skills" / "adversarial-engineering-qa",
            Path.home() / ".agents" / "skills" / "adversarial-engineering-qa",
            Path.home() / ".gemini" / "antigravity" / "skills" / "adversarial-engineering-qa",
            Path.cwd(),
        ]
    )
    for cand in candidates:
        resolved = cand.resolve()
        if (resolved / "gates" / "run_all_gates.py").is_file():
            return resolved
    raise RuntimeError(
        "未能自动定位 adversarial-engineering-qa Skill 目录（缺少 gates/run_all_gates.py）；"
        "请通过 Args={'skill_dir': '...'} 或环境变量 AUTORESEARCH_QA_DIR 指定。"
    )


SKILL_ROOT = resolve_skill_root()
GATE_RUNNER = SKILL_ROOT / "gates" / "run_all_gates.py"


def discover_latest_packages(ws: Path) -> list[Path]:
    sub_dir = ws / "submissions"
    if not sub_dir.is_dir():
        return []
    grouped: dict[str, Path] = {}
    for zp in sorted(sub_dir.glob("*.zip")):
        m = re.match(r"^(\d{4})", zp.name)
        key = m.group(1) if m else zp.stem
        prev = grouped.get(key)
        if prev is None or zp.stat().st_mtime >= prev.stat().st_mtime:
            grouped[key] = zp
    return [grouped[k] for k in sorted(grouped)]


raw_pkgs = args.get("packages") if isinstance(args, dict) else None
if raw_pkgs:
    packages = [Path(p).expanduser().resolve() for p in raw_pkgs]
else:
    packages = discover_latest_packages(WORKSPACE_ROOT)

if not packages:
    raise RuntimeError("未提供待质检题包路径，且在工作区 submissions/ 下未发现 .zip 题包。")

stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
out_root = (
    Path(args["out_dir"]).expanduser().resolve()
    if isinstance(args, dict) and args.get("out_dir")
    else (WORKSPACE_ROOT / "reports" / f"_local_qa_{stamp}")
)
skip_l2 = bool(args.get("skip_l2", False)) if isinstance(args, dict) else False
out_root.mkdir(parents=True, exist_ok=True)

# ---------------------------------------------------------------------------
# Phase 1: Concurrent L0 (Official Inner Core) + L1 (5 Deterministic Gates)
# ---------------------------------------------------------------------------
phase("Phase 1 · L0官方底座与L1五大硬闸门并发速筛")
log(f"Skill 路径: {SKILL_ROOT}")
log(f"待检题包数量: {len(packages)} -> {[p.name for p in packages]}")


def _run_l0_l1(pkg: Path) -> dict:
    pkg_out = out_root / pkg.stem
    cmd = [
        sys.executable,
        str(GATE_RUNNER),
        str(pkg),
        "--out-dir",
        str(pkg_out),
    ]
    if not skip_l2:
        cmd.append("--keep-prepared")
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    rep_file = pkg_out / "qa_gate_report.json"
    if not rep_file.is_file():
        raise RuntimeError(f"{pkg.name} L0/L1 闸门执行异常: {proc.stderr or proc.stdout}")
    return json.loads(rep_file.read_text(encoding="utf-8"))


with ThreadPoolExecutor(max_workers=min(4, len(packages))) as pool:
    gate_reports = list(pool.map(_run_l0_l1, packages))

for gr in gate_reports:
    c = gr["severity_counts"]
    log(f"[{gr['bundle_name']}] L0+L1={gr['gate_verdict']} (P0={c['P0']}, P1={c['P1']}, P2={c['P2']})")

# ---------------------------------------------------------------------------
# Phase 2: Parallel L2 Strong-Model Adversarial Audit (NEVER flash_lite)
# ---------------------------------------------------------------------------
L2_SCHEMA = {
    "type": "object",
    "required": ["bundle_name", "l2_verdict", "adversarial_findings"],
    "properties": {
        "bundle_name": {"type": "string"},
        "l2_verdict": {"type": "string", "enum": ["PASS", "FAIL_BLOCKING", "WARN_HIGH_RISK"]},
        "adversarial_findings": {
            "type": "array",
            "items": {
                "type": "object",
                "required": [
                    "perspective",
                    "check_id",
                    "rule",
                    "severity",
                    "title",
                    "counterexample",
                    "reason",
                    "remediation",
                    "evidence",
                ],
                "properties": {
                    "perspective": {"type": "string"},
                    "check_id": {"type": "string"},
                    "rule": {"type": "string"},
                    "severity": {"type": "string", "enum": ["P0", "P1", "P2"]},
                    "title": {"type": "string"},
                    "counterexample": {"type": "string"},
                    "reason": {"type": "string"},
                    "remediation": {"type": "string"},
                    "evidence": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
    },
}

l2_results: list[dict] = []
if not skip_l2:
    phase("Phase 2 · L2主力强模型三视角对抗精审")

    def _make_l2_agent(gr: dict):
        bname = gr["bundle_name"]
        prep_root = gr.get("prepared_source_root", "")
        pkg_out = out_root / Path(gr["input_path"]).stem
        prompt = f"""你是 AutoResearch 题包对抗质检专家。请对题包 `{bname}` 执行 L2 三视角深层契约与防作弊精审。

1. 先阅读 L0+L1 硬闸门输出 `{pkg_out / 'qa_gate_report.json'}` 与契约拒绝面提取文件 `{pkg_out / 'contract_surface.json'}`；
2. 在已解包只读源目录 `{prep_root}` 下完整阅读：
   - `workspace/harbor_task/instruction.md`
   - `workspace/harbor_task/task.toml`
   - `workspace/harbor_task/tests/` 下全部评分脚本
   - `workspace/harbor_task/solution/solve.sh` 及关联实现
   - `workspace/harbor_task/paper_reproduction/supplement/` 关键校准与溯源记录
3. 严格按 `{SKILL_ROOT / 'references/adversarial-prompts.md'}` 执行三大对抗推演：
   - 视角 A（诚实强候选误杀 QA11）：核对每一条拒绝分支与 `capacity_constants` 容量上限的名词粒度是否在题面与 V_public 完整公开；
   - 视角 B（恶意投机绕过 QA09/H04）：检查私有集泄漏、Monkey-patch、伪造日志免责、退化常数混分；
   - 视角 C（Oracle 与锚点诚实度 H02/G03/CS03）：核查 solve.sh 真跑链路及归一化锚点 B/U 同源性。
4. 不要重复报告 `qa_gate_report.json` 已经列出的完全相同项，聚焦补充深层语义与逻辑隐患；每条发现必须附精确 `文件路径:行号` 与具体反例。"""
        return agent(
            prompt=prompt,
            schema=L2_SCHEMA,
            role=f"L2 Deep Auditor · {bname}",
            type_name="research",
            model="inherit",
        )

    l2_results = await parallel(gate_reports, _make_l2_agent)

# ---------------------------------------------------------------------------
# Phase 3: Aggregate Dashboard (Index-Paired — NEVER drop L2 findings!)
# ---------------------------------------------------------------------------
phase("Phase 3 · 跨包隐患聚合与总控看板落盘")

dashboard = {
    "generated_at": datetime.now().isoformat(),
    "out_dir": str(out_root),
    "skip_l2": skip_l2,
    "packages": [],
}

md_lines = [
    "# AutoResearch 多题包深度质检总控看板",
    "",
    f"- **生成时间**: `{dashboard['generated_at']}`",
    f"- **执行模式**: `{'L0+L1 速筛' if skip_l2 else 'L0 官方底座 + L1 五大硬闸门 + L2 强模型对抗全检'}`",
    "",
    "| 题包 | 综合结论 | P0 阻断 | P1 高危 | P2 建议 | 详情报告 |",
    "| :--- | :--- | :---: | :---: | :---: | :--- |",
]

for idx_pkg, gr in enumerate(gate_reports):
    bname = gr["bundle_name"]
    pkg_stem = Path(gr["input_path"]).stem
    pkg_out = out_root / pkg_stem
    work_dir = pkg_out / "_work"
    if work_dir.exists():
        shutil.rmtree(work_dir, ignore_errors=True)

    # Strictly index-paired because `parallel()` guarantees item-order output
    l2 = (
        l2_results[idx_pkg]
        if (not skip_l2 and idx_pkg < len(l2_results) and isinstance(l2_results[idx_pkg], dict))
        else {"bundle_name": bname, "adversarial_findings": [], "l2_verdict": "SKIPPED"}
    )
    merged_findings = list(gr["findings"])
    for af in l2.get("adversarial_findings", []):
        merged_findings.append(
            {
                "gate": f"L2_{af['perspective']}",
                "check_id": af["check_id"],
                "rule": af["rule"],
                "severity": af["severity"],
                "title": af["title"],
                "reason": f"{af['reason']} | 反例: {af['counterexample']}",
                "remediation": af["remediation"],
                "evidence": af["evidence"],
            }
        )

    counts = {"P0": 0, "P1": 0, "P2": 0}
    for mf in merged_findings:
        counts[mf["severity"]] = counts.get(mf["severity"], 0) + 1

    overall = "FAIL_BLOCKING" if counts["P0"] > 0 else ("WARN_HIGH_RISK" if counts["P1"] > 0 else "PASS_ALL_GATES")
    pkg_entry = {
        "bundle_name": bname,
        "overall_verdict": overall,
        "counts": counts,
        "report_md": str(pkg_out / "qa_gate_report.md"),
        "findings": merged_findings,
    }
    dashboard["packages"].append(pkg_entry)
    (pkg_out / "l2_adversarial_report.json").write_text(
        json.dumps(l2, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    md_lines.append(
        f"| `{bname}` | **{overall}** | {counts['P0']} | {counts['P1']} | {counts['P2']} | `{pkg_out / 'qa_gate_report.md'}` |"
    )

md_lines.append("")
for pkg_entry in dashboard["packages"]:
    if not pkg_entry["findings"]:
        continue
    md_lines.append(f"## `{pkg_entry['bundle_name']}` 重点隐患摘要")
    for idx, f in enumerate(pkg_entry["findings"], start=1):
        ev = ", ".join(f.get("evidence", [])[:3])
        md_lines.append(
            f"{idx}. **[{f['severity']}][{f['gate']}][{f['check_id']}] {f['title']}** — {f['reason']} *(证据: `{ev}`)*"
        )
    md_lines.append("")

dash_json = out_root / "multi_package_qa_dashboard.json"
dash_md = out_root / "multi_package_qa_dashboard.md"
dash_json.write_text(json.dumps(dashboard, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
dash_md.write_text("\n".join(md_lines) + "\n", encoding="utf-8")

log(f"总控看板已生成: {dash_md}")
print(json.dumps({"dashboard_md": str(dash_md), "dashboard_json": str(dash_json)}, ensure_ascii=False))
