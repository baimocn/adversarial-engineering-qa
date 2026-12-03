#!/usr/bin/env python3
"""Trusted-validator regression tests for `scripts/local_preqa_pack.py` (v4.5.1).

Three properties are under test, each against a tiny synthetic Harbor-style package:

1. A *false* fill (blank / generic / fabricated line refs / soft status on a hard finding)
   must NEVER produce `upload_ready == true`.
2. A *diligent* fill (every item cites a real `path:start-end`) must pass and emit a
   `local_preqa_gate_receipt.json` that `verify-receipt` accepts against the same bundle
   and rejects against a drifted bundle.
3. The `advisory` / `not_applicable` escape hatches are closed:
   `blocking: true` cannot be demoted by a soft status; N/A needs a package-specific reason
   and cannot carry findings.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

SKILL_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = SKILL_ROOT / "scripts"
for _p in (str(SCRIPTS_DIR), str(SKILL_ROOT / "gates"), str(SKILL_ROOT / "vendor" / "official" / "unified_qa_v0.5.0" / "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import local_preqa_pack as lpp  # type: ignore  # noqa: E402

INSTRUCTION = (
    "# Task\n"
    "Write `/workspace/solution/model.py` trained with `train.py`. "
    "Do not put `secret` in a file's name. Limit: 500 characters. Disk: 32 GiB. "
    "GPU: H20 single card, 96 GiB VRAM. Agent budget: 2 hours.\n"
)


def _make_pkg(root: Path) -> Path:
    ht = root / "workspace" / "harbor_task"
    (ht / "environment").mkdir(parents=True)
    (ht / "tests").mkdir(parents=True)
    (ht / "solution").mkdir(parents=True)
    (ht / "starter").mkdir(parents=True)
    (root / "expert_evidence").mkdir(parents=True)
    (root / "optimization_evidence").mkdir(parents=True)
    (ht / "task.toml").write_text(
        '[task]\nname = "acme/demo-task"\ntitle = "Demo"\n'
        "[agent]\ntimeout_sec = 7200\n"
        '[verifier]\ntimeout_sec = 600\nenvironment_mode = "separate"\n'
        '[environment]\ngpu_types = ["H20"]\n',
        encoding="utf-8",
    )
    (ht / "instruction.md").write_text(INSTRUCTION, encoding="utf-8")
    (ht / "environment" / "Dockerfile").write_text(
        "FROM nvidia/cuda:12.2.2-cudnn8-devel-ubuntu22.04\nCOPY starter/ /workspace/starter/\n",
        encoding="utf-8",
    )
    (ht / "environment" / "starter").mkdir()
    (ht / "environment" / "starter" / "train.py").write_text("print('train')\n", encoding="utf-8")
    (ht / "tests" / "test.sh").write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\nrm -f /logs/verifier/reward.json\npython3 /tests/grader.py\n",
        encoding="utf-8",
    )
    (ht / "tests" / "grader.py").write_text(
        "import json, math, pathlib\n"
        "assert pathlib.Path('/workspace/solution/model.py').is_file()\n"
        "score = 0.5\nassert math.isfinite(score)\n"
        "open('/logs/verifier/reward.json','w').write(json.dumps({'reward': score}))\n",
        encoding="utf-8",
    )
    (ht / "solution" / "solve.sh").write_text(
        "#!/usr/bin/env bash\necho 'print(1)' > /workspace/solution/model.py\n", encoding="utf-8"
    )
    (ht / "starter" / "train.py").write_text("print('train')\n", encoding="utf-8")
    return ht


def _lines(p: Path) -> int:
    return max(1, len(p.read_text(encoding="utf-8").splitlines()))


def _ref(root: Path, rel: str) -> str:
    fp = root / rel
    return f"{rel}:1-{_lines(fp)}"


SPECIFIC = (
    "本合成题包仅含 instruction.md 所述单一契约：写出 /workspace/solution/model.py，"
    "grader 断言文件存在且 reward 为有限值；已逐行核对 tests/grader.py 与 test.sh 的清理与写分顺序。"
)
NA_REASON = (
    "本包无 expert_evidence/best_method/ 目录（instruction.md 未要求方法筛选血缘），"
    "故该项在本题无实体材料可审。"
)


def _diligent(root: Path) -> dict:
    """A fully-answered worksheet: every item cites the real file it is about."""
    ev = _ref(root, "workspace/harbor_task/tests/grader.py")
    ev_toml = _ref(root, "workspace/harbor_task/task.toml")
    ev_inst = _ref(root, "workspace/harbor_task/instruction.md")

    eng = lpp.official_eng.template()
    eng["score_paths"]["summary"] = SPECIFIC
    eng["score_paths"]["evidence"] = [ev]
    eng["score_paths"]["details"] = SPECIFIC
    for br in eng["score_paths"]["branches"].values():
        br["summary"] = SPECIFIC
        br["evidence"] = [ev]
        br["outcome"] = "verified by reading grader.py"
    for name in ("timeout_budget", "resource_alignment", "controls_logs"):
        eng[name]["summary"] = SPECIFIC
        eng[name]["evidence"] = [ev_toml, ev_inst]
    for name in ("score_scope", "delivery_lineage"):
        eng[name]["status"] = "not_applicable"
        eng[name]["summary"] = NA_REASON
        eng[name]["evidence"] = []
        eng[name]["details"] = NA_REASON
        for br in eng[name].get("branches", {}).values():
            br["summary"] = NA_REASON
            br["evidence"] = []
            br["outcome"] = "not_applicable"

    dc = lpp.official_dc.template()
    for grp in dc["groups"].values():
        grp["status"] = "pass"
        grp["summary"] = SPECIFIC
        grp["evidence"] = [ev_inst, ev_toml]
        for det in grp["details"].values():
            det["summary"] = SPECIFIC
            det["evidence"] = [ev_inst]
    # The official new_intake_protocol auditor enforces structured protocol fields; a
    # diligent reviewer records them (reward file, JSON key, gate penalty, dep lock).
    nip = dc["groups"]["new_intake_protocol"]["details"]
    nip["oracle_entry"]["implementation_paths"] = []
    nip["formal_reward"]["output_files"] = ["/logs/verifier/reward.json"]
    nip["formal_reward"]["json_main_key"] = "reward"
    nip["gate_penalty"]["value"] = -10
    nip["dependency_lock"]["locked"] = True

    def chk(specs):
        return [
            {
                "id": s["id"],
                "status": "pass",
                "summary": SPECIFIC + f"（{s['title']}）",
                "evidence": [ev_inst, ev_toml],
                "findings": [],
            }
            for s in specs
        ]

    return {
        "engineering": eng,
        "delivery_contract": dc,
        "current_056_delta_checks": chk(lpp.CURRENT_056_DELTA_SPECS),
        "rollout_rev727_checks": chk(lpp.ROLLOUT_REV727_SPECS),
        "core_checks": [
            {
                "id": t["id"],
                "status": "pass",
                "summary": SPECIFIC + f"（{t['id']}）",
                "evidence": [ev_inst, ev_toml],
                "findings": [],
            }
            for t in lpp._load_core_check_templates()
        ],
        "key_files_coverage": {
            "content_read_complete": True,
            "files": [
                {"path": r["path"], "sha256": r["sha256"], "disposition": "read", "read_ranges": [[1, r["lines"]]]}
                for r in ws_holder["key_files_coverage"]["files"]
            ],
        },
    }


ws_holder: dict = {}


class TestPreqaValidator(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.base = Path(cls.tmp.name)
        cls.root = cls.base / "cand"
        _make_pkg(cls.root)
        cls.prep_dir = cls.base / "prep"
        cls.prep = lpp.prepare_preqa(cls.root, cls.prep_dir)
        ws_holder["key_files_coverage"] = json.loads(
            (cls.prep_dir / "preqa_worksheet.json").read_text(encoding="utf-8")
        )["key_files_coverage"]

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _finalize(self, mutate, out_name: str):
        ws = json.loads((cls := self).prep_dir.joinpath("preqa_worksheet.json").read_text(encoding="utf-8"))
        good = _diligent(self.root)
        ws.update(good)
        ws["key_files_coverage"]["files"] = good["key_files_coverage"]["files"]
        mutate(ws)
        wspath = self.base / f"{out_name}.json"
        wspath.write_text(json.dumps(ws, ensure_ascii=False), encoding="utf-8")
        return lpp.finalize_preqa(self.root, wspath, self.base / f"out_{out_name}")

    # ---- 1. False fills must be rejected -------------------------------------
    def test_blank_worksheet_is_rejected_with_many_issues(self):
        ws = json.loads((self.prep_dir / "preqa_worksheet.json").read_text(encoding="utf-8"))
        wspath = self.base / "blank.json"
        wspath.write_text(json.dumps(ws, ensure_ascii=False), encoding="utf-8")
        res = lpp.finalize_preqa(self.root, wspath, self.base / "out_blank")
        self.assertFalse(res["upload_ready"])
        self.assertGreater(res["inspection_issue_count"], 20, res)
        self.assertEqual(res["overall_decision"], "FAIL")

    def test_generic_pass_summary_is_rejected(self):
        def m(ws):
            for c in ws["current_056_delta_checks"]:
                c["summary"] = "通过"
        res = self._finalize(m, "generic")
        self.assertFalse(res["upload_ready"])
        self.assertGreaterEqual(res["inspection_issue_count"], 4)

    def test_fabricated_line_ref_is_rejected(self):
        def m(ws):
            ws["current_056_delta_checks"][0]["evidence"] = ["workspace/harbor_task/instruction.md:1-99999"]
        res = self._finalize(m, "fabricated")
        self.assertFalse(res["upload_ready"])
        self.assertEqual(res["inspection_issue_count"], 1)

    def test_unread_key_file_is_rejected(self):
        def m(ws):
            ws["key_files_coverage"]["files"][0]["read_ranges"] = [[1, 1]]
        res = self._finalize(m, "unread")
        self.assertFalse(res["upload_ready"])
        self.assertEqual(res["inspection_issue_count"], 1)

    # ---- 2. Diligent fill passes and receipt binds to the bundle --------------
    def test_diligent_fill_is_upload_ready(self):
        res = self._finalize(lambda ws: None, "good")
        self.assertTrue(res["upload_ready"], json.dumps(res, ensure_ascii=False)[:2000])
        self.assertEqual(res["overall_decision"], "PASS")
        self.assertEqual(res["inspection_issue_count"], 0)

    def test_empty_file_read_ranges_must_be_empty_list(self):
        """v4.5.2: a 0-byte key file has no line 1; `[]` is the only honest answer."""
        import shutil
        root2 = self.base / "cand_empty"
        shutil.copytree(self.root, root2)
        (root2 / "workspace" / "harbor_task" / "solution" / "empty_pkg").mkdir()
        (root2 / "workspace" / "harbor_task" / "solution" / "empty_pkg" / "__init__.py").write_bytes(b"")
        prep_dir = self.base / "prep_empty"; lpp.prepare_preqa(root2, prep_dir)
        ws = json.loads((prep_dir / "preqa_worksheet.json").read_text(encoding="utf-8"))
        saved = ws_holder["key_files_coverage"]
        ws_holder["key_files_coverage"] = ws["key_files_coverage"]  # _diligent reads the holder
        lines_by = {f["path"]: f["lines"] for f in ws["key_files_coverage"]["files"]}
        try:
            ws.update(_diligent(root2))
        finally:
            ws_holder["key_files_coverage"] = saved
        target = "workspace/harbor_task/solution/empty_pkg/__init__.py"
        self.assertIn(target, {f["path"] for f in ws["key_files_coverage"]["files"]})
        self.assertEqual(lines_by[target], 0)
        ws["key_files_coverage"]["content_read_complete"] = True
        for f in ws["key_files_coverage"]["files"]:
            f["disposition"] = "read"
            f["read_ranges"] = [] if lines_by[f["path"]] == 0 else [[1, lines_by[f["path"]]]]
        wspath = self.base / "empty_ok.json"; wspath.write_text(json.dumps(ws, ensure_ascii=False), encoding="utf-8")
        res = lpp.finalize_preqa(root2, wspath, self.base / "out_empty_ok")
        self.assertTrue(res["upload_ready"], res)
        for f in ws["key_files_coverage"]["files"]:
            if f["path"] == target: f["read_ranges"] = [[1, 1]]
        wspath = self.base / "empty_bad.json"; wspath.write_text(json.dumps(ws, ensure_ascii=False), encoding="utf-8")
        res = lpp.finalize_preqa(root2, wspath, self.base / "out_empty_bad")
        self.assertFalse(res["upload_ready"])
        self.assertGreaterEqual(res["inspection_issue_count"], 1)

    def test_receipt_verifies_same_bundle_and_rejects_drift(self):
        res = self._finalize(lambda ws: None, "good2")
        zp = Path(res["preqa_zip_path"])
        self.assertIn("local_preqa", zp.name)
        ok = lpp.verify_preqa_receipt(self.root, zp)
        self.assertTrue(ok["valid"], ok["reasons"])
        with zipfile.ZipFile(zp) as zf:
            ident = json.loads(zf.read("local_preqa_identity.json"))
            self.assertIs(ident["is_official_platform_report"], False)
            self.assertEqual(sorted(zf.namelist())[0], "local_preqa_gate_receipt.json")
        drifted = self.base / "drifted"
        import shutil

        shutil.copytree(self.root, drifted)
        (drifted / "workspace" / "harbor_task" / "instruction.md").write_text(INSTRUCTION + "\nextra\n", encoding="utf-8")
        bad = lpp.verify_preqa_receipt(drifted, zp)
        self.assertFalse(bad["valid"])
        self.assertTrue(any("不一致" in r for r in bad["reasons"]), bad["reasons"])

    def test_zip_name_without_local_preqa_prefix_is_refused(self):
        with self.assertRaises(ValueError):
            lpp.finalize_preqa(self.root, self.base / "blank.json", self.base / "out_x", zip_out=self.base / "report.zip")

    # ---- 3. Advisory / N/A escape hatches are closed ---------------------------
    def test_blocking_true_cannot_be_demoted_by_advisory_status(self):
        def m(ws):
            c = ws["core_checks"][0]
            c["status"] = "advisory"
            c["findings"] = [
                {
                    "reason": "instruction.md 与 task.toml 的 GPU 契约相互矛盾，候选会按错误显存规划。",
                    "remediation": "统一两处 gpu_types 与题面 GPU 句。",
                    "evidence": ["workspace/harbor_task/instruction.md:1-2"],
                    "blocking": True,
                }
            ]
        res = self._finalize(m, "demote")
        self.assertFalse(res["upload_ready"])
        self.assertEqual(res["static_056_blocking_count"], 1, res)
        self.assertEqual(res["overall_decision"], "FAIL")

    def test_advisory_status_without_severity_still_blocks(self):
        def m(ws):
            c = ws["core_checks"][0]
            c["status"] = "advisory"
            c["findings"] = [
                {
                    "reason": "instruction.md 与 task.toml 的 GPU 契约相互矛盾，候选会按错误显存规划。",
                    "remediation": "统一两处 gpu_types 与题面 GPU 句。",
                    "evidence": ["workspace/harbor_task/instruction.md:1-2"],
                }
            ]
        res = self._finalize(m, "demote2")
        self.assertFalse(res["upload_ready"])
        self.assertEqual(res["static_056_blocking_count"], 1, res)

    def test_explicit_nonblocking_finding_is_advisory_not_blocking(self):
        def m(ws):
            c = ws["core_checks"][0]
            c["status"] = "fail"
            c["findings"] = [
                {
                    "reason": "instruction.md 中存在一处不影响契约语义与候选执行的拼写笔误，属低风险卫生项。",
                    "remediation": "仅修正该处拼写，不改动任何契约常量或评测逻辑。",
                    "evidence": ["workspace/harbor_task/instruction.md:1-2"],
                    "blocking": False,
                }
            ]
        res = self._finalize(m, "nonblock")
        self.assertTrue(res["upload_ready"], res)
        self.assertEqual(res["static_056_blocking_count"], 0)
        self.assertEqual(res["static_056_decision"], "WARN")

    def test_na_with_findings_is_rejected(self):
        def m(ws):
            c = ws["current_056_delta_checks"][0]
            c["status"] = "not_applicable"
            c["summary"] = NA_REASON
            c["evidence"] = []
            c["findings"] = [
                {
                    "reason": "instruction.md 与 task.toml 的 GPU 契约相互矛盾，候选会按错误显存规划。",
                    "remediation": "统一两处 gpu_types 与题面 GPU 句。",
                    "evidence": ["workspace/harbor_task/instruction.md:1-2"],
                }
            ]
        res = self._finalize(m, "na_findings")
        self.assertFalse(res["upload_ready"])
        self.assertGreaterEqual(res["inspection_issue_count"], 1)

    def test_na_with_bare_na_summary_is_rejected(self):
        def m(ws):
            c = ws["current_056_delta_checks"][0]
            c["status"] = "not_applicable"
            c["summary"] = "不适用"
            c["evidence"] = []
        res = self._finalize(m, "na_bare")
        self.assertFalse(res["upload_ready"])
        self.assertGreaterEqual(res["inspection_issue_count"], 1)

    def test_resolve_finding_blocking_matrix(self):
        f = {"reason": "x" * 30, "remediation": "y" * 30}
        self.assertTrue(lpp._resolve_finding_blocking({**f, "blocking": True}, "advisory"))
        self.assertFalse(lpp._resolve_finding_blocking({**f, "blocking": False}, "fail"))
        self.assertTrue(lpp._resolve_finding_blocking(dict(f), "pass"))
        self.assertTrue(lpp._resolve_finding_blocking({**f, "severity": "P0"}, "advisory"))
        self.assertFalse(lpp._resolve_finding_blocking({**f, "severity": "P1"}, "advisory"))

    def test_confirmed_defect_in_blast_radius_completes_inspection_and_blocks_upload(self):
        """v4.6.0: Read-only audit marking `confirmed_defect` yields inspection_complete=True & upload_ready=False."""
        def m(ws):
            ws["blast_radius_ledger"] = {
                "prev_provided": True,
                "items": [
                    {
                        "id": "BR-001",
                        "token": "nobody",
                        "hit_ref": "workspace/harbor_task/tests/grader.py:1-2",
                        "snippet": "nobody",
                        "disposition": "confirmed_defect",
                        "reason": "只读冷启动审计坐实此处漏改仍使用旧 nobody 用户，导致降权目录 EACCES。",
                    }
                ],
            }
        res = self._finalize(m, "br_defect")
        self.assertTrue(res["inspection_complete"], res)
        self.assertEqual(res["blast_radius_unreviewed_count"], 0)
        self.assertFalse(res["upload_ready"])
        self.assertGreaterEqual(res["static_056_blocking_count"], 1)

    # ---- v4.6.2: Disclosure-Source Rule (instruction.md only, V_public never counts) ----
    def test_unconditional_structural_gate_not_in_instruction_is_blocking(self):
        """A cross-member structural gate absent from instruction.md must be a P0 blocking finding."""
        surface = {
            "verifier_rejection_branches": [
                {
                    "file": "workspace/harbor_task/tests/submission_contract.py",
                    "line": 689,
                    "condition": "len(view_counts) != 1",
                    "scope": "unconditional",
                    "excerpt": (
                        "if len(view_counts) != 1:\n"
                        '    raise CandidateError("FORMAT_ERROR", "All members must declare the same number of views.")'
                    ),
                }
            ]
        }
        findings = lpp._check_unconditional_disclosure(self.root, surface)
        self.assertEqual(len(findings), 1, findings)
        self.assertTrue(findings[0]["blocking"])
        self.assertEqual(findings[0]["severity"], "P0")
        self.assertIn("未披露", findings[0]["reason"])

    def test_unconditional_structural_gate_disclosed_in_instruction_passes(self):
        """When instruction.md states the same-views rule locally, no finding is raised."""
        inst = self.root / "workspace" / "harbor_task" / "instruction.md"
        original = inst.read_text(encoding="utf-8")
        try:
            inst.write_text(
                original
                + "\nAcross every readout type, all members must declare the same number of views; "
                "mixing different view counts is rejected.\n",
                encoding="utf-8",
            )
            surface = {
                "verifier_rejection_branches": [
                    {
                        "file": "workspace/harbor_task/tests/submission_contract.py",
                        "line": 689,
                        "condition": "len(view_counts) != 1",
                        "scope": "unconditional",
                        "excerpt": (
                            "if len(view_counts) != 1:\n"
                            '    raise CandidateError("FORMAT_ERROR", "All members must declare the same number of views.")'
                        ),
                    }
                ]
            }
            findings = lpp._check_unconditional_disclosure(self.root, surface)
            self.assertEqual(findings, [], findings)
        finally:
            inst.write_text(original, encoding="utf-8")

    def test_public_dev_narrower_than_verifier_is_blocking(self):
        """2001-v65 class: public Dev `evaluate.py` missing `seq_len` / `**dict` must block."""
        starter = self.root / "workspace" / "harbor_task" / "environment" / "starter"
        starter.mkdir(parents=True, exist_ok=True)
        dev = starter / "evaluate.py"
        original_dev = dev.read_text(encoding="utf-8") if dev.exists() else None
        tests_dir = self.root / "workspace" / "harbor_task" / "tests"
        grader = tests_dir / "grader.py"
        original_grader = grader.read_text(encoding="utf-8") if grader.exists() else None
        try:
            dev.write_text(
                "import json\nfrom types import SimpleNamespace\n"
                "def main():\n"
                "    dims = {'d_model': 64}\n"
                "    dims.update(json.load(open('model_config.json')))\n"
                "    model_cfg = SimpleNamespace(task_name='cls', d_model=dims['d_model'], dropout=0.1)\n",
                encoding="utf-8",
            )
            grader.write_text(
                "import json\nfrom types import SimpleNamespace\n"
                "def score():\n"
                "    dims = {'d_model': 64, 'dropout': 0.1}\n"
                "    dims.update(json.load(open('model_config.json')))\n"
                "    dims['seq_len'] = 256\n"
                "    model_cfg = SimpleNamespace(**dims)\n",
                encoding="utf-8",
            )
            findings = lpp._check_public_dev_verifier_disclosure(self.root)
            self.assertGreaterEqual(len(findings), 1, findings)
            self.assertTrue(findings[0]["blocking"])
            self.assertIn("public_dev", findings[0]["rule"])
        finally:
            if original_dev is None:
                dev.unlink(missing_ok=True)
            else:
                dev.write_text(original_dev, encoding="utf-8")
            if original_grader is None:
                grader.unlink(missing_ok=True)
            else:
                grader.write_text(original_grader, encoding="utf-8")

    def test_strong_review_gate_requires_second_reviewer(self):
        """v4.6.2: contract-disclosure P1 items keep upload_ready false until a 2nd reviewer signs."""
        item = {
            "track": "static_056",
            "check_id": "QA11",
            "rule": "task_contract",
            "blocking": False,
            "severity": "P1",
            "reason": "题面未披露跨成员等视图数硬门，属 disclosure 类高风险项。",
            "evidence": ["workspace/harbor_task/tests/submission_contract.py:689"],
        }
        ws = {"filler_model": "weak-model"}
        self.assertFalse(lpp._strong_review_gate_satisfied(ws, [], [item]))
        ws["strong_review"] = {"reviewer": "weak-model", "reviewed_findings": [0]}
        self.assertFalse(lpp._strong_review_gate_satisfied(ws, [], [item]))  # same model rejected
        ws["strong_review"] = {"reviewer": "strong-model", "reviewed_findings": [0]}
        self.assertTrue(lpp._strong_review_gate_satisfied(ws, [], [item]))
        ws["strong_review"] = {"reviewer": "strong-model", "reviewed_findings": []}
        self.assertFalse(lpp._strong_review_gate_satisfied(ws, [], [item]))  # missing item rejected

    def test_strong_review_gate_not_triggered_by_plain_spelling_note(self):
        """A pure spelling/style P1 must NOT require a strong re-review."""
        item = {
            "track": "static_056",
            "check_id": "QA11",
            "rule": "task_contract",
            "blocking": False,
            "severity": "P1",
            "reason": "instruction.md 中存在一处拼写笔误，属低风险卫生项。",
            "evidence": ["workspace/harbor_task/instruction.md:1"],
        }
        self.assertTrue(lpp._strong_review_gate_satisfied({}, [], [item]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
