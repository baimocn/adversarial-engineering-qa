import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
EXTRACT_SCRIPT = SKILL_ROOT / "scripts" / "extract_worklist.py"
ALIGN_SCRIPT = SKILL_ROOT / "scripts" / "check_align.py"


class ExtractWorklistTests(unittest.TestCase):
    def _build_synthetic_zip(self, tmp: Path, inject_excess_777777: bool = False, revoke_hist_txt: bool = True) -> Path:
        pkg_zip = tmp / "synthetic_task.zip"
        shared_contract = (
            'def check_views(view_counts):\n'
            '    if len(view_counts) != 1:\n'
            '        raise ValueError("FORMAT_ERROR: All members must declare the same number of views.")\n'
        )
        grader_extra = ""
        if inject_excess_777777:
            grader_extra = (
                'def check_hidden_len(src):\n'
                '    if len(src) > 777777:\n'
                '        raise RuntimeError("FORMAT_ERROR: hidden cap")\n'
            )

        grader_py = (
            'import json\n'
            'from submission_contract import check_views\n'
            'MAX_FROZEN_SOURCE_CHARS = 1600000\n'
            'MAX_FROZEN_SOURCE_BYTES = 1600000\n'
            'def _is_private_name(name):\n'
            '    """识别私有物料文件名本身。"""\n'
            '    return name.lower() in {"anchors", "test_labels"}\n'
            'def scan_submission(dirs, files):\n'
            '    for name in dirs:\n'
            '        if _is_private_name(name):\n'
            '            raise ValueError("LABEL_LEAK: private dir")\n'
            'def risky_eval(private_path, cand_stdout):\n'
            '    try:\n'
            '        open(private_path).read()\n'
            '        json.loads("{}")\n'
            '    except Exception:\n'
            '        if "OOM" in cand_stdout:\n'
            '            return 0\n'
            '        write_reward(-10)\n'
            + grader_extra
        )

        with zipfile.ZipFile(pkg_zip, "w") as zf:
            zf.writestr(
                "workspace/harbor_task/task.toml",
                'artifacts = ["/workspace/solution"]\n'
                '[task]\nname = "demo"\ntime_limit_seconds = 7200\n'
                '[environment]\ncpus = 8\nmemory_mb = 16384\ngpus = 1\ngpu_types = ["H20"]\nstorage_mb = 32768\n'
                '[verifier]\nenvironment_mode = "separate"\ntimeout_sec = 3600\n'
                '[verifier.environment]\ncpus = 4\nmemory_mb = 8192\ngpus = 0\nstorage_mb = 16384\n'
                '[submit]\nreward_file = "/logs/verifier/reward.json"\n',
            )
            zf.writestr(
                "workspace/harbor_task/instruction.md",
                "# Task\nSource size must be <= 1600000 characters.\n"
                "LABEL_LEAK triggers only when a file's name equals anchors.\n",
            )
            zf.writestr(
                "workspace/harbor_task/environment/Dockerfile",
                "FROM python:3.11-slim@sha256:1111111111111111111111111111111111111111111111111111111111111111\n"
                "COPY requirements.txt constraints.txt /tmp/\n"
                "RUN pip install -r /tmp/requirements.txt -c /tmp/constraints.txt\n"
                "COPY public_eval/ /workspace/public_eval/\n"
                "COPY secret_seed/ /workspace/secret_seed/\n"
                "RUN rm -rf /workspace/secret_seed\n",
            )
            zf.writestr("workspace/harbor_task/environment/requirements.txt", "numpy==1.26.4\ntorch==2.4.1\n")
            zf.writestr("workspace/harbor_task/environment/constraints.txt", "numpy==1.26.3\ntorch==2.4.1\n")
            zf.writestr("workspace/harbor_task/environment/public_eval/submission_contract.py", shared_contract)
            zf.writestr("workspace/harbor_task/environment/secret_seed/leak.txt", "secret\n")

            zf.writestr("workspace/harbor_task/tests/.dockerignore", "qa05_regression.py\n")
            zf.writestr(
                "workspace/harbor_task/tests/Dockerfile",
                "FROM python:3.11-slim@sha256:1111111111111111111111111111111111111111111111111111111111111111\n"
                "COPY requirements.txt /tmp/requirements.txt\n"
                "COPY test.sh grader.py submission_contract.py /tests/\n",
            )
            zf.writestr("workspace/harbor_task/tests/requirements.txt", "numpy==1.26.4\ntorch==2.6.0\n")
            zf.writestr(
                "workspace/harbor_task/tests/test.sh",
                "#!/bin/bash\nrm -f /logs/verifier/reward.json\npython3 /tests/grader.py\n",
            )
            zf.writestr("workspace/harbor_task/tests/submission_contract.py", shared_contract)
            zf.writestr("workspace/harbor_task/tests/grader.py", grader_py)
            zf.writestr(
                "workspace/harbor_task/tests/qa05_regression.py",
                'def test_reg():\n    if True:\n        raise AssertionError("FORMAT_ERROR: unit test noise")\n',
            )
            zf.writestr("workspace/harbor_task/solution/solve.sh", "#!/bin/bash\necho ok\n")
            zf.writestr("expert_evidence/nop_trial/verifier/reward.json", '{"reward": -9.641584358476253e-05}\n')
            zf.writestr("expert_evidence/nop_trial/verifier/reward.txt", "-0.000096\n")
            zf.writestr(
                "expert_evidence/nop_trial/README.md",
                "reward.txt 已撤销正式成绩落点，仅作历史留档。\n" if revoke_hist_txt else "NOP trial summary.\n",
            )
        return pkg_zip

    def test_worklist_slices_public_mirrors_f2_seams_and_injected_excess(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            pkg_zip = self._build_synthetic_zip(tmp, inject_excess_777777=True, revoke_hist_txt=False)
            out_dir = tmp / "prep"
            proc = subprocess.run(
                [sys.executable, "-I", str(EXTRACT_SCRIPT), "--zip", str(pkg_zip), "--out-dir", str(out_dir)],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            wl = json.loads((out_dir / "worklist.json").read_text(encoding="utf-8"))

            # S0: qa05_regression.py 被剔除，COPY-then-rm 层泄漏被捕获
            part = wl["partition"]
            self.assertIn("workspace/harbor_task/tests/grader.py", part["T_trusted"])
            self.assertNotIn("workspace/harbor_task/tests/qa05_regression.py", part["T_trusted"])
            self.assertEqual(len(part["dockerfile_layer_leak_leads"]), 1)

            # Pack 1: check_views 因公开镜像自动豁免（防 F1 误报），而 F2 与 777777 均保留在残余表（零假阴性）
            p1 = wl["pack1_contract"]
            self.assertEqual(p1["auto_exempt_public_mirror_count"], 1)
            guards = [r["guard_chain"] for r in p1["reverse_rejections_for_review"]]
            self.assertTrue(any("for name in dirs -> if _is_private_name(name)" in g for g in guards))
            self.assertTrue(any("777777" in g for g in guards))
            # 同词干异单位口径缝对（CHARS vs BYTES）被捕获
            self.assertEqual(len(p1["unit_seam_candidates"]), 1)
            self.assertEqual(p1["unit_seam_candidates"][0]["stem"], "MAX_FROZEN_SOURCE")

            # Pack 2: 区分同镜像冲突（numpy 1.26.4 vs 1.26.3）与跨镜像差异（torch 2.4.1 vs 2.6.0），并抓出双 reward 超容差无撤销
            p2 = wl["pack2_replicas"]
            same_pkgs = [x["package"] for x in p2["dependency_conflicts_same_image"]]
            cross_pkgs = [x["package"] for x in p2["dependency_differences_cross_image"]]
            self.assertEqual(same_pkgs, ["numpy"])
            self.assertEqual(cross_pkgs, ["torch"])
            hr = p2["historical_dual_reward_dirs"][0]
            self.assertFalse(hr["within_1e12_tol"])
            self.assertEqual(hr["revocation_mention_files"], [])

            # Pack 3: 粗 except 转 -10 与读取候选 stdout 均被标出
            p3 = wl["pack3_attribution"]
            self.assertEqual(p3["broad_catch_to_penalty_lead_count"], 1)
            self.assertEqual(p3["candidate_stream_in_handler_count"], 1)

    def test_check_align_enforces_90_check_ids_and_l0_blocking(self):
        # 校准目录里的 0823_F2_aligned.json 必须 0 FAIL 通过
        f2_json = SKILL_ROOT / "calibration" / "0823_F2_aligned.json"
        proc_ok = subprocess.run(
            [sys.executable, "-I", str(ALIGN_SCRIPT), str(f2_json)],
            capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(proc_ok.returncode, 0, proc_ok.stdout + proc_ok.stderr)

        # 非法 CS01、自由文本 requirement_source、L0 但 blocking=false 均须拦截
        with tempfile.TemporaryDirectory() as tmpdir:
            bad = Path(tmpdir) / "bad.json"
            bad.write_text(
                json.dumps({
                    "findings": [{
                        "rule": "task_contract",
                        "code": "auto9999.custom_defect",
                        "check_id": "CS01",
                        "level": "L0",
                        "blocking": False,
                        "evidence": ["instruction.md:10"],
                        "reason": "x" * 90 + " 静态可达，不声称本机已发生",
                        "remediation": "修一行，无需改其他部分",
                        "requirement_source": "rev2189 free text",
                    }]
                }),
                encoding="utf-8",
            )
            proc_bad = subprocess.run(
                [sys.executable, "-I", str(ALIGN_SCRIPT), str(bad)],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertNotEqual(proc_bad.returncode, 0)
            self.assertIn("CS01", proc_bad.stdout)
            self.assertIn("level=='L0'", proc_bad.stdout)
            self.assertIn("requirement_source", proc_bad.stdout)
            # auto9999.<defect> 泛化题号前缀应合法，不报 code 语法错
            self.assertNotIn("code 'auto9999.custom_defect'", proc_bad.stdout)


if __name__ == "__main__":
    unittest.main()
