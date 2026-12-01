# Antigravity Dynamic Workflow: Multi-Package AutoResearch Deep QA (v4.3 Dual-Track + 4-Module L2)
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
split_l2_modules = bool(args.get("split_l2_modules", True)) if isinstance(args, dict) else True
out_root.mkdir(parents=True, exist_ok=True)

# ---------------------------------------------------------------------------
# Phase 1: Concurrent L0 (Official Inner Core) + L1 (5 Dual-Track Gates)
# ---------------------------------------------------------------------------
phase("Phase 1 · L0官方底座与L1双轨硬闸门并发速筛")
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
    s056 = gr.get("static_056_counts", gr["severity_counts"])
    r689 = gr.get("rollout_rev689_counts", {"P0": 0, "P1": 0, "P2": 0})
    log(
        f"[{gr['bundle_name']}] static_056={gr.get('static_056_verdict', gr['gate_verdict'])} "
        f"(P0={s056['P0']}, P1={s056['P1']}) | rollout_rev689={gr.get('rollout_rev689_verdict', 'N/A')} "
        f"(P0={r689['P0']}, P1={r689['P1']})"
    )

# ---------------------------------------------------------------------------
# Phase 2: Parallel L2 Four-Module Closed-Loop Audit (Dual-Track, Anti-Hallucination)
# ---------------------------------------------------------------------------
L2_SCHEMA = {
    "type": "object",
    "required": ["bundle_name", "static_056_decision", "rollout_rev689_decision", "adversarial_findings"],
    "properties": {
        "bundle_name": {"type": "string"},
        "static_056_decision": {"type": "string", "enum": ["PASS", "WARN", "FAIL"]},
        "rollout_rev689_decision": {"type": "string", "enum": ["PASS", "WARN", "FAIL"]},
        "adversarial_findings": {
            "type": "array",
            "items": {
                "type": "object",
                "required": [
                    "module",
                    "track",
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
                    "module": {"type": "string"},
                    "track": {"type": "string", "enum": ["static_056", "rollout_rev689"]},
                    "check_id": {"type": "string"},
                    "rule": {"type": "string"},
                    "severity": {"type": "string", "enum": ["P0", "P1", "P2"]},
                    "title": {"type": "string"},
                    "counterexample": {"type": "string"},
                    "grep_verification": {"type": "string"},
                    "reason": {"type": "string"},
                    "remediation": {"type": "string"},
                    "evidence": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
    },
}

L2_MODULE_SPECS = [
    (
        "M1_score_paths",
        "m1_score_paths",
        "专注审查 tests/ 四结果路径（Normal 精度/API/权限穿越、Candidate -10 与诊断一致、Trusted 无分非零退出、Interruption 清理与原子落盘时序）及内场沙箱边界（禁 Landlock、H20 禁新挂 /proc、两步 unshare、共享内核 RLIMIT_NPROC+通用UID+BLAS单线程）。",
    ),
    (
        "M2_contract_and_dev",
        "m2_contract_and_dev",
        "专注反查 tests/ 全部拒绝分支/AST 规则/容量与子时限是否在 instruction.md + V_public 完整披露（上报未披露前必须 grep 核实 0 命中），并审查 public_eval/ 可用性、旧结果清理与 2h 整链超时预算。",
    ),
    (
        "M3_deps_and_assets",
        "m3_deps_and_assets",
        "专注审查 Work/Judge Dockerfile、requirements/constraints 直接与传递依赖及离线 wheelhouse 真实锁定、5 维资源声明（含磁盘）、task.toml [task].name 与 gpu_types 实际运行卡对齐（0.5.6-current.2）、以及公开/私有数据实体存在性与隔离。",
    ),
    (
        "M4_oracle_and_lineage",
        "m4_oracle_and_lineage",
        "专注审查 solution/solve.sh 真实执行与路径闭合、anchors B/U/R 及训练循环边界 eval()/RNG 消耗顺序与 optimization_evidence 原生 train.log 的同协议同源性（0.5.6-current.2），以及 expert_evidence/best_method/ 与当前 tests/ 合同的一致性。",
    ),
]

l2_merged_by_pkg: list[dict] = []
if not skip_l2:
    phase("Phase 2 · L2四模块闭环对抗精审" + ("（分域并行）" if split_l2_modules else "（单包统一）"))

    if split_l2_modules:
        jobs: list[tuple[int, dict, str, str, str]] = []
        for idx_pkg, gr in enumerate(gate_reports):
            for mod_id, target_key, mod_desc in L2_MODULE_SPECS:
                jobs.append((idx_pkg, gr, mod_id, target_key, mod_desc))

        def _make_mod_agent(job: tuple[int, dict, str, str, str]):
            _, gr, mod_id, target_key, mod_desc = job
            bname = gr["bundle_name"]
            prep_root = gr.get("prepared_source_root", "")
            pkg_out = out_root / Path(gr["input_path"]).stem
            targets = (gr.get("contract_surface") or {}).get("l2_audit_targets", {}).get(target_key, [])
            prompt = f"""你是 AutoResearch 题包对抗质检专家，负责对题包 `{bname}` 执行 **{mod_id}** 专项深度精审。

1. 先阅读 `{SKILL_ROOT / 'references/adversarial-prompts.md'}`（重点看 {mod_id} 条款与反幻觉铁律）、`{pkg_out / 'qa_gate_report.json'}`（优先关注 `static_056_findings`）与 `{pkg_out / 'contract_surface.json'}`；
2. 专项任务：{mod_desc}
3. 在只读源目录 `{prep_root}` 下完整阅读本模块目标文件：{json.dumps(targets, ensure_ascii=False)}（必要时关联阅读 `instruction.md`、`task.toml`、`tests/`）；
4. 严禁凭印象报「未披露」：任何未披露声明必须先字面 grep 核实 `instruction.md` 与 `starter/` 为 0 命中；每条发现必须给精确 `文件路径:行号`、最小反例与正确 `track` (`static_056` vs `rollout_rev689`)。"""
            return agent(
                prompt=prompt,
                schema=L2_SCHEMA,
                role=f"L2 {mod_id} · {bname}",
                type_name="research",
                model="inherit",
            )

        mod_results = await parallel(jobs, _make_mod_agent)
        grouped: dict[int, list[dict]] = {i: [] for i in range(len(gate_reports))}
        for (idx_pkg, _, _, _, _), res in zip(jobs, mod_results):
            if isinstance(res, dict):
                grouped[idx_pkg].append(res)
        for idx_pkg, gr in enumerate(gate_reports):
            sub_list = grouped[idx_pkg]
            all_af: list[dict] = []
            s056_dec = "PASS"
            r689_dec = "PASS"
            for sr in sub_list:
                all_af.extend(sr.get("adversarial_findings") or [])
                if sr.get("static_056_decision") == "FAIL":
                    s056_dec = "FAIL"
                elif sr.get("static_056_decision") == "WARN" and s056_dec == "PASS":
                    s056_dec = "WARN"
                if sr.get("rollout_rev689_decision") == "FAIL":
                    r689_dec = "FAIL"
                elif sr.get("rollout_rev689_decision") == "WARN" and r689_dec == "PASS":
                    r689_dec = "WARN"
            l2_merged_by_pkg.append(
                {
                    "bundle_name": gr["bundle_name"],
                    "static_056_decision": s056_dec,
                    "rollout_rev689_decision": r689_dec,
                    "adversarial_findings": all_af,
                }
            )
    else:
        def _make_full_agent(gr: dict):
            bname = gr["bundle_name"]
            prep_root = gr.get("prepared_source_root", "")
            pkg_out = out_root / Path(gr["input_path"]).stem
            prompt = f"""你是 AutoResearch 题包对抗质检专家。请对题包 `{bname}` 严格按 `{SKILL_ROOT / 'references/adversarial-prompts.md'}` 执行 M1–M4 四模块闭环对抗精审。

1. 先阅读 `{pkg_out / 'qa_gate_report.json'}`（优先关注 `static_056_findings`）与 `{pkg_out / 'contract_surface.json'}`（重点看 `l2_audit_targets`）；
2. 在 `{prep_root}` 完整核查 M1 (`tests/`)、M2 (`instruction.md` + `public_eval/`)、M3 (`Dockerfile/requirements*` + 资产)、M4 (`solution/` + `expert_evidence/best_method/` + 校准材料)；
3. 严守反幻觉铁律（未披露类声明必先 grep 原文 0 命中）与双轨裁决规则，附精确 `文件路径:行号` 与最小反例。"""
            return agent(
                prompt=prompt,
                schema=L2_SCHEMA,
                role=f"L2 Full Auditor · {bname}",
                type_name="research",
                model="inherit",
            )

        l2_merged_by_pkg = await parallel(gate_reports, _make_full_agent)

# ---------------------------------------------------------------------------
# Phase 3: Dual-Track Dashboard Aggregation
# ---------------------------------------------------------------------------
phase("Phase 3 · 跨包双轨隐患聚合与总控看板落盘")

dashboard = {
    "generated_at": datetime.now().isoformat(),
    "out_dir": str(out_root),
    "skip_l2": skip_l2,
    "split_l2_modules": split_l2_modules,
    "packages": [],
}

md_lines = [
    "# AutoResearch 多题包深度质检双轨总控看板（v4.3）",
    "",
    f"- **生成时间**: `{dashboard['generated_at']}`",
    f"- **执行模式**: `{'L0+L1 双轨速筛' if skip_l2 else ('L0+L1 + L2 四模块分域并审' if split_l2_modules else 'L0+L1 + L2 四模块单包精审')}`",
    "",
    "| 题包 | 0.5.6 静态验收 (`static_056`) | 内场终检 (`rollout_rev689`) | 0.5.6 P0/P1 | 终检 P0/P1 | 详情报告 |",
    "| :--- | :--- | :--- | :---: | :---: | :--- |",
]

for idx_pkg, gr in enumerate(gate_reports):
    bname = gr["bundle_name"]
    pkg_stem = Path(gr["input_path"]).stem
    pkg_out = out_root / pkg_stem
    work_dir = pkg_out / "_work"
    if work_dir.exists():
        shutil.rmtree(work_dir, ignore_errors=True)

    l2 = (
        l2_merged_by_pkg[idx_pkg]
        if (not skip_l2 and idx_pkg < len(l2_merged_by_pkg) and isinstance(l2_merged_by_pkg[idx_pkg], dict))
        else {"bundle_name": bname, "static_056_decision": "SKIPPED", "rollout_rev689_decision": "SKIPPED", "adversarial_findings": []}
    )
    merged_findings = list(gr["findings"])
    for af in l2.get("adversarial_findings", []):
        merged_findings.append(
            {
                "gate": f"L2_{af.get('module', 'adversarial')}",
                "track": af.get("track", "static_056"),
                "check_id": af["check_id"],
                "rule": af["rule"],
                "severity": af["severity"],
                "title": af["title"],
                "reason": f"{af['reason']} | 反例: {af['counterexample']}",
                "remediation": af["remediation"],
                "evidence": af["evidence"],
            }
        )

    s056 = {"P0": 0, "P1": 0, "P2": 0}
    r689 = {"P0": 0, "P1": 0, "P2": 0}
    for mf in merged_findings:
        bucket = r689 if mf.get("track") == "rollout_rev689" else s056
        bucket[mf["severity"]] = bucket.get(mf["severity"], 0) + 1

    s056_verdict = (
        "FAIL"
        if (s056["P0"] > 0 or l2.get("static_056_decision") == "FAIL")
        else ("WARN" if s056["P1"] > 0 else "PASS")
    )
    r689_verdict = (
        "FAIL"
        if (r689["P0"] > 0 or l2.get("rollout_rev689_decision") == "FAIL")
        else ("WARN" if (r689["P1"] > 0 or l2.get("rollout_rev689_decision") == "WARN") else "PASS")
    )

    pkg_entry = {
        "bundle_name": bname,
        "static_056_verdict": s056_verdict,
        "rollout_rev689_verdict": r689_verdict,
        "static_056_counts": s056,
        "rollout_rev689_counts": r689,
        "report_md": str(pkg_out / "qa_gate_report.md"),
        "findings": merged_findings,
    }
    dashboard["packages"].append(pkg_entry)
    (pkg_out / "l2_adversarial_report.json").write_text(
        json.dumps(l2, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    md_lines.append(
        f"| `{bname}` | **{s056_verdict}** | **{r689_verdict}** | {s056['P0']}/{s056['P1']} | {r689['P0']}/{r689['P1']} | `{pkg_out / 'qa_gate_report.md'}` |"
    )

md_lines.append("")
for pkg_entry in dashboard["packages"]:
    if not pkg_entry["findings"]:
        continue
    md_lines.append(f"## `{pkg_entry['bundle_name']}` 重点隐患摘要")
    for idx, f in enumerate(pkg_entry["findings"], start=1):
        ev = ", ".join(f.get("evidence", [])[:3])
        md_lines.append(
            f"{idx}. **[{f.get('track','static_056')}][{f['severity']}][{f['gate']}][{f['check_id']}] {f['title']}** — {f['reason']} *(证据: `{ev}`)*"
        )
    md_lines.append("")

dash_json = out_root / "multi_package_qa_dashboard.json"
dash_md = out_root / "multi_package_qa_dashboard.md"
dash_json.write_text(json.dumps(dashboard, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
dash_md.write_text("\n".join(md_lines) + "\n", encoding="utf-8")

log(f"双轨总控看板已生成: {dash_md}")
print(json.dumps({"dashboard_md": str(dash_md), "dashboard_json": str(dash_json)}, ensure_ascii=False))
