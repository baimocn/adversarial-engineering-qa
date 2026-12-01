#!/usr/bin/env python3
"""Comprehensive v4.1 regression test suite covering real field-report hazard classes & anti-false-positive guards."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

SKILL_ROOT = Path(__file__).resolve().parents[1]
GATES_DIR = SKILL_ROOT / "gates"
if str(GATES_DIR) not in sys.path:
    sys.path.insert(0, str(GATES_DIR))

from common import load_bundle, safe_extract_zip
from gate_056_delta import run_gate_056_delta
from gate_contract_surface import run_gate_contract_surface
from gate_fault_attribution import run_gate_fault_attribution
from gate_replica_sync import run_gate_replica_sync
from gate_rollout_rev689 import run_gate_rollout_rev689


def _make_minimal_bundle(root: Path) -> Path:
    ht = root / "workspace" / "harbor_task"
    (ht / "environment").mkdir(parents=True)
    (ht / "tests").mkdir(parents=True)
    (ht / "solution").mkdir(parents=True)
    (ht / "paper_reproduction" / "supplement").mkdir(parents=True)

    (ht / "task.toml").write_text(
        "[agent]\ntimeout_sec = 3600\n[verifier]\ntimeout_sec = 600\n",
        encoding="utf-8",
    )
    (ht / "instruction.md").write_text(
        "# Task\nWrite `/workspace/solution/model.py`. Do not put `secret` in a file's name. Limit: 500 characters. Disk: 32 GiB.\n",
        encoding="utf-8",
    )
    (ht / "environment" / "Dockerfile").write_text(
        "FROM nvidia/cuda:12.2.2-cudnn8-devel-ubuntu22.04\nCOPY starter/ /workspace/starter/\n",
        encoding="utf-8",
    )
    (ht / "tests" / "test.sh").write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\nrm -f /logs/verifier/reward.json\npython3 /tests/grader.py\n",
        encoding="utf-8",
    )
    (ht / "tests" / "grader.py").write_text(
        "import json, math, pathlib\nassert pathlib.Path('/workspace/solution/model.py').is_file()\nscore = 0.5\nassert math.isfinite(score)\nopen('/logs/verifier/reward.json','w').write(json.dumps({'reward': score}))\n",
        encoding="utf-8",
    )
    (ht / "solution" / "solve.sh").write_text(
        "#!/usr/bin/env bash\necho 'print(1)' > /workspace/solution/model.py\n",
        encoding="utf-8",
    )
    return ht


class TestOuterGatesV41(unittest.TestCase):
    def test_clean_minimal_bundle_has_zero_findings(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _make_minimal_bundle(root)
            b = load_bundle(root)
            all_f = [
                *run_gate_056_delta(b),
                *run_gate_contract_surface(b)[0],
                *run_gate_fault_attribution(b),
                *run_gate_rollout_rev689(b),
                *run_gate_replica_sync(b),
            ]
            self.assertEqual(all_f, [])

    def test_2001_anti_false_positive_forbidden_regex_and_landlock_docstring(self) -> None:
        """Verify 2001-v61 patterns (re.compile(r'reward\\.txt') & docstring mentioning landlock) produce ZERO P0s."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ht = _make_minimal_bundle(root)
            (ht / "tests" / "grader.py").write_text(
                '''import json, math, pathlib, re
FORBIDDEN_SOURCE_PATTERNS = [
    (re.compile(r"reward\\.json"), "forbidden"),
    (re.compile(r"reward\\.txt"), "forbidden"),
]
def _audit_block(st):
    """Records Landlock self-test status (landlock) for audit only."""
    return st.get("harness_landlock", {})
assert pathlib.Path('/workspace/solution/model.py').is_file()
score = 0.5
assert math.isfinite(score)
open('/logs/verifier/reward.json', 'w').write(json.dumps({'reward': score}))
''',
                encoding="utf-8",
            )
            b = load_bundle(root)
            f1 = run_gate_056_delta(b)
            f4 = run_gate_rollout_rev689(b)
            self.assertEqual([f for f in [*f1, *f4] if f.severity == "P0"], [])

    def test_zip_slip_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            bad_zip = p / "evil.zip"
            with zipfile.ZipFile(bad_zip, "w") as zf:
                zf.writestr("../escape.txt", "boom")
            with self.assertRaises(ValueError):
                safe_extract_zip(bad_zip, p / "out")

    def test_056_dual_reward_equal_and_mismatch_plus_dep_conflicts_and_offline_debs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ht = _make_minimal_bundle(root)
            # Equal dual reward in historical dir -> P1; mismatched in selected -> P0
            ev1 = root / "expert_evidence" / "selected_run"
            ev1.mkdir(parents=True)
            (ev1 / "reward.json").write_text('{"reward": 0.42}', encoding="utf-8")
            (ev1 / "reward.txt").write_text("0.42\n", encoding="utf-8")
            # Missing provenance
            (ht / "paper_reproduction" / "supplement" / "manifest.json").write_text(
                json.dumps({"adopted_method_id": "iter_3_improved"}), encoding="utf-8"
            )
            # requirements.txt vs constraints.txt conflict (0340-v31)
            (ht / "environment" / "requirements.txt").write_text("PyYAML==6.0.2\n", encoding="utf-8")
            (ht / "environment" / "constraints.txt").write_text("pyyaml==6.0.3\n", encoding="utf-8")
            # Offline debs/Packages mismatch + third-party PPA
            (ht / "environment" / "debs").mkdir()
            (ht / "environment" / "debs" / "Packages").write_text(
                "Package: unzip\nVersion: 6.0-25ubuntu1.1\n\n", encoding="utf-8"
            )
            (ht / "environment" / "Dockerfile").write_text(
                "FROM nvidia/cuda:12.2.2-cudnn8-devel-ubuntu22.04\n"
                "RUN echo 'deb [trusted=yes] file:/tmp/debs ./' > /etc/apt/sources.list && apt-get install -y unzip=6.0-25ubuntu1.2\n"
                "RUN add-apt-repository ppa:deadsnakes/ppa\n",
                encoding="utf-8",
            )
            b = load_bundle(root)
            findings = run_gate_056_delta(b)
            titles = " | ".join(f.title for f in findings)
            self.assertIn("并存", titles)
            self.assertIn("provenance.json", titles)
            self.assertIn("pip 依赖版本冲突", titles)
            self.assertIn("离线 APT 钉版失配", titles)
            self.assertIn("第三方 PPA", titles)

    def test_contract_surface_dir_overreach_byte_drift_and_undisclosed_cap(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ht = _make_minimal_bundle(root)
            (ht / "tests" / "grader.py").write_text(
                """import os, pathlib
MAX_FROZEN_SOURCE_BYTES = 1048576
_MAX_CKPT_BYTES = 4 * 1024 ** 3
def _is_private_name(n): return 'secret' in n
walker = os.walk('/workspace/solution')
for r, dirs, files in walker:
    for d in dirs:
        if _is_private_name(d):
            raise RuntimeError('bad dir')
sz = pathlib.Path('/workspace/solution/model.py').stat().st_size
""",
                encoding="utf-8",
            )
            b = load_bundle(root)
            findings, surface = run_gate_contract_surface(b)
            titles = " | ".join(f.title for f in findings)
            self.assertIn("子目录名", titles)
            self.assertIn("字节数", titles)
            self.assertIn("MAX_FROZEN_SOURCE_BYTES", titles)
            self.assertIn("_MAX_CKPT_BYTES", titles)
            self.assertEqual(len(surface["capacity_constants"]), 2)

    def test_fault_attribution_crlf_nested_def_popen_deadlock_and_zero_emit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ht = _make_minimal_bundle(root)
            # CRLF in solve.sh (2768 rollout failure)
            (ht / "solution" / "solve.sh").write_bytes(b"#!/usr/bin/env bash\r\necho ok\r\n")
            # Nested def called before binding + Popen PIPE wait deadlock + safe_emit(0.0) on InfraError
            (ht / "tests" / "grader.py").write_text(
                """import subprocess
def outer():
    x = _helper()
    def _helper():
        return 1
    return x

def run_child():
    p = subprocess.Popen(["echo", "hi"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    p.wait()

class InfraError(Exception): pass
def safe_emit(v, status): pass
try:
    outer()
except InfraError:
    safe_emit(0.0, "ERROR")
""",
                encoding="utf-8",
            )
            b = load_bundle(root)
            findings = run_gate_fault_attribution(b)
            titles = " | ".join(f.title for f in findings)
            self.assertIn("CRLF", titles)
            self.assertIn("嵌套函数", titles)
            self.assertIn("PIPE 缓冲区阻塞", titles)
            self.assertIn("写入 0.0", titles)

    def test_oracle_private_path_and_cli_flag_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ht = _make_minimal_bundle(root)
            (ht / "solution" / "train.py").write_text(
                "import argparse\np = argparse.ArgumentParser()\np.add_argument('--tta_hflip', action='store_true')\np.parse_args()\n",
                encoding="utf-8",
            )
            (ht / "solution" / "solve.sh").write_text(
                "#!/usr/bin/env bash\nDATA=/tests/hidden_assets/d.dat\npython3 /solution/train.py --no-tta-hflip\n",
                encoding="utf-8",
            )
            b = load_bundle(root)
            findings = run_gate_replica_sync(b)
            titles = " | ".join(f.title for f in findings)
            self.assertIn("独占的 /tests/", titles)
            self.assertIn("--no-tta-hflip", titles)

    def test_v42_semantic_tiering_and_official_codes(self) -> None:
        """Verify all 11 v4.2 semantic alignments against official platform docs."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ht = _make_minimal_bundle(root)
            # 1. CUDA 11.8 & 12.4 must BOTH be P1 (not P0), Compose & secret mount must be P1,
            #    arm64 & snapshot.ubuntu.com & DinD & naked unshare -m must be P0, B-C01/B-C02 exact IDs!
            (root / "bak").mkdir()
            (root / "bak" / "task.toml").write_text('docker_image = "foo"\n', encoding="utf-8")
            (ht / "task.toml").write_text(
                'docker_image = "bar"\n[agent]\ngpus = 1\ngpu_types = ["A100"]\n',
                encoding="utf-8",
            )
            (ht / "docker-compose.yml").write_text("version: '3'\n", encoding="utf-8")
            (ht / "environment" / "Dockerfile").write_text(
                "FROM --platform=linux/arm64 nvidia/cuda:11.8.0-devel-ubuntu22.04\n"
                "RUN --mount=type=secret,id=s sed -i 's/archive/snapshot.ubuntu.com/' /etc/apt/sources.list\n"
                "RUN pip install -i https://pypi.tuna.tsinghua.edu.cn/simple pkg && npm install foo\n"
                "RUN echo 'deb [trusted=yes] file:/tmp/debs ./' > /etc/apt/sources.list\n",
                encoding="utf-8",
            )
            (ht / "tests" / "sandbox.py").write_text(
                "import os, subprocess\n"
                "def lock(): landlock_create_ruleset()\n"
                "subprocess.run(['unshare', '-m', 'true'])\n"
                "s = '/var/run/docker.sock'\n",
                encoding="utf-8",
            )
            # Git LFS pointer masquerading as weight file (Case 3 -> P0)
            (ht / "environment" / "weights.safetensors").write_text(
                "version https://git-lfs.github.com/spec/v1\noid sha256:abc\nsize 12345\n",
                encoding="utf-8",
            )
            (ht / "paper_reproduction" / "supplement" / "manifest.json").write_text(
                json.dumps({"adopted_method_id": "v2_opt", "reference_normalized_score": 0.92}),
                encoding="utf-8",
            )

            b = load_bundle(root)
            f1 = run_gate_056_delta(b)
            f4 = run_gate_rollout_rev689(b)
            by_title = {f.title: f for f in [*f1, *f4]}

            # Exact P0 checks
            self.assertTrue(any(f.check_id == "B-C01" and f.severity == "P0" for f in f4))
            self.assertTrue(any(f.check_id == "B-C02" and f.severity == "P0" for f in f4))
            self.assertTrue(any(f.check_id == "B-C04" and f.severity == "P0" for f in f1))  # npm without bnpm
            self.assertTrue(any(f.check_id == "QA21" and f.severity == "P0" for f in f1))   # provenance != B-C01
            self.assertTrue(any("Git LFS" in t and f.severity == "P0" for t, f in by_title.items()))
            self.assertTrue(any("linux/amd64" in t and f.severity == "P0" for t, f in by_title.items()))
            self.assertTrue(any("Docker Socket" in t and f.severity == "P0" for t, f in by_title.items()))
            self.assertTrue(any("未配合 -U/-Ur" in t and f.severity == "P0" for t, f in by_title.items()))

            # Exact P1 (NOT P0!) checks
            self.assertTrue(any("CUDA 版本 (11.8)" in t and f.severity == "P1" for t, f in by_title.items()))
            self.assertTrue(any("Compose" in t and f.severity == "P1" for t, f in by_title.items()))
            self.assertTrue(any("--mount=type=secret" in t and f.severity == "P1" for t, f in by_title.items()))
            self.assertTrue(any("关闭签名" in t and f.severity == "P1" for t, f in by_title.items()))
            self.assertTrue(any("非官方镜像源" in t and f.severity == "P1" for t, f in by_title.items()))
            self.assertTrue(any("gpu_types" in t and f.severity == "P1" for t, f in by_title.items()))

    def test_v43_dual_track_separation_and_l2_targets(self) -> None:
        """Verify rollout_rev689 advisories do NOT pollute static_056 verdict, and l2_audit_targets covers all 4 modules."""
        from run_all_gates import audit_single_bundle

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ht = _make_minimal_bundle(root)
            (ht / "environment" / "starter").mkdir(parents=True)
            (ht / "environment" / "starter" / "train.py").write_text("print('start')\n", encoding="utf-8")
            (ht / "environment" / "public_eval").mkdir(parents=True)
            (ht / "environment" / "public_eval" / "eval_dev.py").write_text("print('ok')\n", encoding="utf-8")
            (root / "expert_evidence" / "best_method").mkdir(parents=True)
            (root / "expert_evidence" / "best_method" / "train.py").write_text("print('best')\n", encoding="utf-8")
            (root / "optimization_evidence").mkdir(parents=True)
            (root / "optimization_evidence" / "summary.json").write_text("{}\n", encoding="utf-8")
            # Valid Harbor task.toml + ONLY rollout_rev689 P1 warnings: CUDA 11.8 + gpus=0 CPU spec + 3σ text
            (ht / "task.toml").write_text(
                '[agent]\ntimeout_sec = 3600\n'
                '[environment]\nbuild_timeout_sec = 600\n'
                '[verifier]\ntimeout_sec = 600\nenvironment_mode = "separate"\n'
                '[verifier.environment]\ngpus = 0\ncpus = 8\nmemory_mb = 16384\n',
                encoding="utf-8",
            )
            (ht / "tests" / "Dockerfile").write_text(
                "FROM python:3.11-slim\nCOPY grader.py /tests/grader.py\nCOPY test.sh /tests/test.sh\n",
                encoding="utf-8",
            )
            (ht / "instruction.md").write_text(
                "# Molecule Task\nWrite `/workspace/solution/model.py`. Disk: 20 GiB. Must exceed 3σ.\n",
                encoding="utf-8",
            )
            (ht / "environment" / "Dockerfile").write_text(
                "FROM nvidia/cuda:11.8.0-devel-ubuntu22.04\nCOPY starter/ /workspace/starter/\n",
                encoding="utf-8",
            )
            rep = audit_single_bundle(root, root / "_out")
            self.assertEqual(rep["static_056_verdict"], "PASS_DETERMINISTIC_GATES", msg=rep["static_056_findings"])
            self.assertEqual(rep["rollout_rev689_verdict"], "WARN_HIGH_RISK")
            targets = rep["contract_surface"]["l2_audit_targets"]
            self.assertTrue(any("eval_dev.py" in p for p in targets["m2_contract_and_dev"]))
            self.assertTrue(any("best_method/train.py" in p for p in targets["m4_oracle_and_lineage"]))

    def test_v43_unseen_synthetic_domain_general_invariants_and_anti_fp(self) -> None:
        """Brand-new unseen molecular-property task verifying ALL v4.3 general static rules & anti-FP guards."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ht = _make_minimal_bundle(root)
            # Remove disk budget from instruction.md -> should trigger QA15 static_056 P1
            (ht / "instruction.md").write_text(
                "# Molecular Property Prediction\nWrite `/workspace/solution/model.py`.\n",
                encoding="utf-8",
            )
            # Floating apt + sparse direct pip + unpinned requirements
            (ht / "environment" / "Dockerfile").write_text(
                "FROM python:3.11-slim\n"
                "RUN apt-get update && apt-get install -y libopenblas-dev gcc\n"
                "COPY requirements.txt /tmp/requirements.txt\n"
                "RUN pip install -r /tmp/requirements.txt\n",
                encoding="utf-8",
            )
            (ht / "environment" / "requirements.txt").write_text(
                "torch==2.4.0\nrdkit>=2023.9.1\n",
                encoding="utf-8",
            )
            # Placeholder hidden_assets with inject_contract.json and ZERO real data files
            (ht / "tests" / "hidden_assets").mkdir(parents=True)
            (ht / "tests" / "hidden_assets" / "inject_contract.json").write_text('{"mode": "inject"}\n', encoding="utf-8")
            # Dual reward within 1e-4 rounding tolerance -> must NOT claim numerical disagreement
            ev = root / "expert_evidence" / "trial_old_superseded"
            ev.mkdir(parents=True)
            (ev / "reward.json").write_text('{"reward": 0.12345678}\n', encoding="utf-8")
            (ev / "reward.txt").write_text("0.123457\n", encoding="utf-8")

            # Verifier testing:
            # (1) nested def inside for-loop called before def -> P0
            # (2) Popen(PIPE)+while poll() before communicate() -> P1
            # (3) Safe Drainer & single-pipe readline() -> ZERO FP!
            # (4) mkdtemp() + nobody WITHOUT chmod -> P1; WITH chmod -> ZERO FP!
            # (5) Mixed -1 and -10 penalties + non-numeric error sentinel -> P1
            (ht / "tests" / "grader.py").write_text(
                """import json, math, os, pathlib, subprocess, tempfile, time

def check_loop_scope(items):
    for x in items:
        if x > 0:
            v = _late_fn(x)
        def _late_fn(y):
            return y + 1

def bad_poll_before_comm():
    p = subprocess.Popen(["echo", "x"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    while p.poll() is None:
        time.sleep(0.05)
    return p.communicate()

def safe_drainer_child():
    p = subprocess.Popen(["echo", "x"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    _d = _Drainer(p.stdout)
    p.wait(timeout=5)

def safe_proto_stream(logf):
    p = subprocess.Popen(["echo", "x"], stdout=subprocess.PIPE, stderr=logf)
    line = p.stdout.readline()
    p.wait(timeout=5)
    return line

def bad_mkdtemp_nobody():
    parent = tempfile.mkdtemp(prefix="chem_")
    subprocess.Popen(["true"], cwd=parent, user="nobody")

def safe_mkdtemp_nobody():
    parent = tempfile.mkdtemp(prefix="chem_ok_")
    os.chmod(parent, 0o755)
    subprocess.Popen(["true"], cwd=parent, user="nobody")

def score_paths(args, ok):
    if not ok:
        write_reward(args.out, -10.0)
        write_reward(args.out, -1.0)
        json.dump({"error": "infra_failed"}, args.out)
    assert pathlib.Path('/workspace/solution/model.py').is_file()
    assert math.isfinite(0.5)
    open('/logs/verifier/reward.json', 'w').write(json.dumps({'reward': 0.5}))
""",
                encoding="utf-8",
            )
            # test.sh missing stale reward cleanup
            (ht / "tests" / "test.sh").write_text(
                "#!/usr/bin/env bash\nset -euo pipefail\npython3 /tests/grader.py /logs/verifier/reward.json\n",
                encoding="utf-8",
            )

            # Landlock symbolic-constant call with fallback -> rollout_rev689 P1 (must NOT be silently swallowed)
            (ht / "tests" / "sandbox_ll.py").write_text(
                """import ctypes
_SYS_LANDLOCK_CREATE_RULESET = 444
def apply_ll():
    report = {"applied": False, "self_test": "skipped"}
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.syscall(_SYS_LANDLOCK_CREATE_RULESET, 0, 0, 0) < 0:
        return report
    report["applied"] = True
    return report
""",
                encoding="utf-8",
            )

            b = load_bundle(root)
            f1 = run_gate_056_delta(b)
            f2, _ = run_gate_contract_surface(b)
            f3 = run_gate_fault_attribution(b)
            f4 = run_gate_rollout_rev689(b)
            all_titles = [f.title for f in [*f1, *f2, *f3]]
            joined = " | ".join(all_titles)

            # Assert all new general catches fire
            self.assertIn("浮动在线 APT", joined)
            self.assertIn("未精确钉版", joined)
            self.assertIn("传递依赖锁", joined)
            self.assertIn("仅含注入契约声明", joined)
            self.assertIn("磁盘容量声明", joined)
            self.assertIn("局部嵌套函数 `_late_fn`", joined)
            self.assertIn("函数 `bad_poll_before_comm`", joined)
            self.assertTrue(
                any(
                    "bad_poll_before_comm" in f.title and f.severity == "P0" and f.track == "static_056"
                    for f in f3
                )
            )
            self.assertTrue(
                any(
                    "Landlock" in f.title and f.severity == "P1" and f.track == "rollout_rev689"
                    for f in f4
                )
            )
            self.assertIn("函数 `bad_mkdtemp_nobody`", joined)
            self.assertIn("混用 `-1` 与 `-10`", joined)
            self.assertIn("非数值 error 哨兵", joined)
            self.assertIn("未先清理既有正式 reward", joined)

            # Assert ZERO false positives on safe siblings & rounding tolerance
            self.assertNotIn("safe_drainer_child", joined)
            self.assertNotIn("safe_proto_stream", joined)
            self.assertNotIn("safe_mkdtemp_nobody", joined)
            self.assertNotIn("数值实质不一致", joined)

    def test_v44_current2_rev727_and_rlimit_nproc_general_invariants(self) -> None:
        """Unseen synthetic time-series task verifying ALL v4.4 invariants & anti-FP guards (zero task overfitting)."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ht = _make_minimal_bundle(root)

            # 1. [task] missing `name` (P0) + gpu_types=["H20", "L20"] vs formal A100-SXM4-80GB result.json (static_056 P0)
            (ht / "task.toml").write_text(
                '[task]\ntitle = "Synthetic Forecasting"\n'
                '[environment]\ngpus = 1\ngpu_types = ["H20", "L20"]\nstorage_mb = 16384\n'
                '[agent]\ntimeout_sec = 3600\n'
                '[verifier]\ntimeout_sec = 600\n',
                encoding="utf-8",
            )
            b_run = root / "optimization_evidence" / "baseline_runs" / "seed_0"
            r_run = root / "optimization_evidence" / "reference_runs" / "seed_0"
            b_run.mkdir(parents=True)
            r_run.mkdir(parents=True)
            (b_run / "result.json").write_text(
                json.dumps({"hardware": {"nvidia_smi_gpu_names": ["NVIDIA A100-SXM4-80GB"]}}),
                encoding="utf-8",
            )
            (r_run / "result.json").write_text(
                json.dumps({"hardware": {"nvidia_smi_gpu_names": ["NVIDIA A100-SXM4-80GB"]}}),
                encoding="utf-8",
            )
            # Formal log shows `eval step 5000` BEFORE `train step 5000`
            (r_run / "train.log").write_text(
                "train step 4500 loss 0.2\neval step 5000 metric 0.81\ntrain step 5000 loss 0.19\n",
                encoding="utf-8",
            )
            # Solution trainer defers boundary eval (`if eval_due and step < cfg.max_steps:`) without RNG save/restore
            (ht / "solution" / "runner.py").write_text(
                "import numpy as np\n"
                "class Runner:\n"
                "    def eval(self): return np.random.randn()\n"
                "    def fit(self, cfg):\n"
                "        eval_due = True\n"
                "        for step in range(cfg.max_steps + 1):\n"
                "            if eval_due and step < cfg.max_steps:\n"
                "                self.eval()\n",
                encoding="utf-8",
            )

            # 2. Offline `--no-index --find-links /wheels -r requirements.txt` missing pinned package
            wdir = ht / "environment" / "wheels"
            wdir.mkdir(parents=True)
            (wdir / "numpy-1.26.4-cp311-cp311-manylinux_2_17_x86_64.whl").write_bytes(b"PK")
            (ht / "environment" / "requirements.txt").write_text(
                "numpy==1.26.4\nscipy==1.13.1\n",
                encoding="utf-8",
            )
            (ht / "environment" / "Dockerfile").write_text(
                "FROM nvidia/cuda:12.2.2-cudnn8-devel-ubuntu22.04\n"
                "COPY wheels /wheels\n"
                "COPY requirements.txt /tmp/requirements.txt\n"
                "RUN pip install --no-index --find-links /wheels -r /tmp/requirements.txt\n",
                encoding="utf-8",
            )

            # 3. H20 bwrap `--proc /proc` (P0) + RLIMIT_NPROC=1 with shared UID 10001 in preexec_fn (P0)
            (ht / "tests" / "bad_iso.py").write_text(
                "import os, resource, subprocess\n"
                "def run_bwrap():\n"
                "    subprocess.run(['bwrap', '--ro-bind', '/', '/', '--proc', '/proc', 'python3', 'x.py'])\n"
                "def run_nproc():\n"
                "    def _pre():\n"
                "        resource.setrlimit(resource.RLIMIT_NPROC, (1, 1))\n"
                "        os.setuid(10001)\n"
                "    subprocess.Popen(['python3', 'cand.py'], preexec_fn=_pre)\n",
                encoding="utf-8",
            )

            b_bad = load_bundle(root)
            f1_bad = run_gate_056_delta(b_bad)
            f4_bad = run_gate_rollout_rev689(b_bad)
            f5_bad = run_gate_replica_sync(b_bad)

            self.assertTrue(any("current.actual_gpu_declaration_conflict" in f.title and f.severity == "P0" for f in f1_bad))
            self.assertTrue(any("离线 pip wheelhouse 缺失" in f.title and f.severity == "P0" for f in f1_bad))
            self.assertTrue(any("训练循环疑似将边界评测推迟" in f.title and f.severity == "P1" for f in f5_bad))
            self.assertTrue(any("缺失原生 Harbor 必填的 name 字段" in f.title and f.severity == "P0" for f in f4_bad))
            self.assertTrue(any("bubblewrap (bwrap) 挂载了新 /proc" in f.title and f.severity == "P0" for f in f4_bad))
            self.assertTrue(any("RLIMIT_NPROC=1" in f.title and f.severity == "P0" for f in f4_bad))

            # 4. Now repair ALL 6 issues cleanly -> verify ZERO findings (anti-false-positive check!)
            (ht / "task.toml").write_text(
                '[task]\nname = "forecast/synth01"\ntitle = "Synthetic Forecasting"\n'
                '[environment]\ngpus = 1\ngpu_types = ["H20", "A100-SXM4-80GB"]\nstorage_mb = 16384\n'
                '[agent]\ntimeout_sec = 3600\n'
                '[verifier]\ntimeout_sec = 600\n',
                encoding="utf-8",
            )
            (wdir / "scipy-1.13.1-cp311-cp311-manylinux_2_17_x86_64.whl").write_bytes(b"PK")
            (ht / "solution" / "runner.py").write_text(
                "import numpy as np\n"
                "class Runner:\n"
                "    def eval(self): return np.random.randn()\n"
                "    def fit(self, cfg):\n"
                "        eval_due = True\n"
                "        for step in range(cfg.max_steps + 1):\n"
                "            if eval_due:\n"
                "                self.eval()\n"
                "        self.eval()\n",
                encoding="utf-8",
            )
            # Replace bad_iso.py with compliant 2-step unshare + dedicated high UID 42199 + pinned BLAS threads
            (ht / "tests" / "bad_iso.py").write_text(
                "import os, resource\n"
                "os.environ['OMP_NUM_THREADS'] = '1'\n"
                "os.environ['OPENBLAS_NUM_THREADS'] = '1'\n"
                "os.environ['MKL_NUM_THREADS'] = '1'\n"
                "def enter_2step_userns():\n"
                "    os.unshare(os.CLONE_NEWUSER)\n"
                "    open('/proc/self/setgroups', 'w').write('deny')\n"
                "    open('/proc/self/uid_map', 'w').write('0 42199 1')\n"
                "    open('/proc/self/gid_map', 'w').write('0 42199 1')\n"
                "    os.unshare(os.CLONE_NEWNS)\n"
                "    resource.setrlimit(resource.RLIMIT_NPROC, (128, 128))\n",
                encoding="utf-8",
            )

            b_ok = load_bundle(root)
            all_ok = [
                *run_gate_056_delta(b_ok),
                *run_gate_rollout_rev689(b_ok),
                *run_gate_replica_sync(b_ok),
            ]
            self.assertEqual(all_ok, [], msg=[f.to_dict() for f in all_ok])

    def test_v46_universal_invariants_vs_heuristic_downgrades(self) -> None:
        """v4.6.0: Verify universal deterministic invariants (official fingerprint/agent_execution, .pyc,
        0444 .dockerignore, comparison_summary GPU, rev 819 cpus/memory_mb) vs downgraded P1 heuristics."""
        import stat as _stat
        import zipfile as _zipfile

        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "bundle"
            ht = _make_minimal_bundle(root)
            (root / "expert_evidence").mkdir(parents=True, exist_ok=True)
            (root / "optimization_evidence").mkdir(parents=True, exist_ok=True)

            # 1. comparison_summary.json string hardware + gpu_types=["H20","L20"] + cpus/memory_mb on gpus=1
            (ht / "task.toml").write_text(
                '[task]\nname = "autoresearch/synth2001"\n'
                '[environment]\ngpus = 1\ncpus = 16\nmemory_mb = 65536\ngpu_types = ["H20", "L20"]\nstorage_mb = 16384\n'
                '[agent]\ntimeout_sec = 3600\n'
                '[verifier]\ntimeout_sec = 600\n',
                encoding="utf-8",
            )
            (root / "optimization_evidence" / "comparison_summary.json").write_text(
                json.dumps({"hardware": "Formal Baseline & Reference executed on NVIDIA GeForce RTX 4090"}),
                encoding="utf-8",
            )
            # instruction.md mentions RTX 4080 SUPER -> must be downgraded P1 (NOT P0!)
            (ht / "instruction.md").write_text(
                "# Task\nGPU environment: H20 / RTX 4090 / RTX 4080 SUPER.\n",
                encoding="utf-8",
            )
            # solve.sh defaults DEVICE=cpu on gpus=1 -> heuristic P1 (NOT P0!)
            (ht / "solution" / "solve.sh").write_text(
                '#!/usr/bin/env bash\nDEVICE="${DEVICE:-cpu}"\npython3 train.py --device "${DEVICE}"\n',
                encoding="utf-8",
            )
            (ht / "solution" / "train.py").write_text(
                "import argparse\np = argparse.ArgumentParser()\np.add_argument('--device')\np.parse_args()\n",
                encoding="utf-8",
            )
            # Verifier splits privilege-drop spawn user vs chown user -> heuristic P1
            (ht / "tests" / "grader.py").write_text(
                'import os, pwd, subprocess\n'
                'def _user_kw():\n    return {"user": "candidate999"}\n'
                'def _chown_dir(d):\n    uid = pwd.getpwnam("nobody").pw_uid\n    os.chown(d, uid, 65534)\n'
                'def run():\n    subprocess.Popen(["echo"], **_user_kw())\n',
                encoding="utf-8",
            )
            # Pollute harbor_task with a stray .pyc + stale agent_execution[0].task_binding in run_summary.json
            (ht / "tests" / "__pycache__").mkdir(parents=True, exist_ok=True)
            (ht / "tests" / "__pycache__" / "grader.cpython-312.pyc").write_bytes(b"\x00\x01\x02")
            (root / "expert_evidence" / "trajectory_codex.json").write_text("[]\n", encoding="utf-8")
            (root / "expert_evidence" / "run_summary.json").write_text(
                json.dumps(
                    {
                        "task_binding": {"hash_profile": "harbor-task-inputs-v1", "task_content_sha256": "0" * 64},
                        "agent_execution": [
                            {"task_binding": {"hash_profile": "harbor-task-inputs-v1", "task_content_sha256": "1" * 64}}
                        ],
                    }
                ),
                encoding="utf-8",
            )
            # Add a 0444 .dockerignore and pack into a zip so zip mode inspection is exercised
            di = ht / "environment" / ".dockerignore"
            di.write_text("__pycache__\n", encoding="utf-8")
            zpath = Path(td) / "synth.zip"
            with _zipfile.ZipFile(zpath, "w") as zf:
                for fp in sorted(p for p in root.rglob("*") if p.is_file()):
                    rel = fp.relative_to(root).as_posix()
                    zi = _zipfile.ZipInfo(rel)
                    mode = 0o444 if fp.name == ".dockerignore" else 0o644
                    zi.external_attr = (_stat.S_IFREG | mode) << 16
                    zf.writestr(zi, fp.read_bytes())

            b = load_bundle(zpath)
            try:
                f1 = run_gate_056_delta(b)
                f3 = run_gate_fault_attribution(b)
                f4 = run_gate_rollout_rev689(b)
                f5 = run_gate_replica_sync(b)
            finally:
                b.cleanup()

            # Universal deterministic invariants MUST be P0:
            self.assertTrue(any("字节码缓存文件" in f.title and f.severity == "P0" for f in f1), f1)
            self.assertTrue(any("task_hash_mismatch" in f.title and f.severity == "P0" for f in f1), f1)
            self.assertTrue(any("actual_gpu_declaration_conflict" in f.title and f.severity == "P0" for f in f1), f1)
            self.assertTrue(any(".dockerignore 文件权限异常" in f.title and f.severity == "P0" for f in f4), f4)

            # Rev 819 & cross-task heuristics MUST be P1 (never P0!):
            self.assertTrue(any("显式指定了 CPU/内存规格" in f.title and f.severity == "P1" for f in f4), f4)
            self.assertTrue(any("疑似默认指定 CPU 执行" in f.title and f.severity == "P1" for f in f5), f5)
            self.assertTrue(any("提及的 GPU 卡型" in f.title and f.severity == "P1" for f in f5), f5)
            self.assertTrue(any("chown 目标用户" in f.title and f.severity == "P1" for f in f3), f3)

    def test_v461_public_dev_verifier_symmetry_and_unconditional_rejection_scope(self) -> None:
        """v4.6.1: Verify G5 catches public Dev vs Verifier `SimpleNamespace` / contract cap drift (P1)
        and G2 extracts `CandidateError` branches with `unconditional` vs `conditional` scope."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "bundle"
            ht = _make_minimal_bundle(root)
            # 1. Public Dev evaluate.py rebuilds fixed-key SimpleNamespace missing `seq_len` & `**dims`
            starter = ht / "environment" / "starter"
            starter.mkdir(parents=True, exist_ok=True)
            (starter / "evaluate.py").write_text(
                "import json\nfrom types import SimpleNamespace\n"
                "def main():\n"
                "    dims = {'d_model': 64}\n"
                "    dims.update(json.load(open('model_config.json')))\n"
                "    model_cfg = SimpleNamespace(task_name='cls', d_model=dims['d_model'], dropout=0.1)\n",
                encoding="utf-8",
            )
            # Formal verifier injects `seq_len` and unpacks `**dims`
            (ht / "tests" / "grader.py").write_text(
                "import json\nfrom types import SimpleNamespace\n"
                "class CandidateError(Exception): pass\n"
                "def score(members, custom=False):\n"
                "    dims = {'d_model': 64, 'dropout': 0.1}\n"
                "    dims.update(json.load(open('model_config.json')))\n"
                "    dims['task_name'] = 'cls'\n"
                "    dims['seq_len'] = 256\n"
                "    model_cfg = SimpleNamespace(**dims)\n"
                "    if len(set(len(m['views']) for m in members)) != 1:\n"
                "        raise CandidateError('FORMAT_ERROR', 'All members must declare same views')\n"
                "    if custom:\n"
                "        if len(members) > 8:\n"
                "            raise CandidateError('READOUT_ERROR', 'custom member cap')\n",
                encoding="utf-8",
            )
            # Shared contract drift in public_eval
            pub_eval = ht / "environment" / "public_eval"
            pub_eval.mkdir(parents=True, exist_ok=True)
            (pub_eval / "submission_contract.py").write_text("MAX_VIEW_MEMBERS = 16\n", encoding="utf-8")
            (ht / "tests" / "submission_contract.py").write_text("MAX_VIEW_MEMBERS = 24\nMAX_NEW_CAP = 100\n", encoding="utf-8")

            b = load_bundle(root)
            try:
                f2, surf = run_gate_contract_surface(b)
                f5 = run_gate_replica_sync(b)
            finally:
                b.cleanup()

            self.assertTrue(
                any("候选模型配置透传/协议注入疑似不对称" in f.title and f.severity == "P1" for f in f5),
                f5,
            )
            self.assertTrue(
                any("顶层限额常量不一致" in f.title and f.severity == "P1" for f in f5),
                f5,
            )
            rej = surf.get("verifier_rejection_branches", [])
            uncond = [r for r in rej if "same views" in r.get("excerpt", "") and r.get("scope") == "unconditional"]
            cond = [r for r in rej if "custom member cap" in r.get("excerpt", "") and str(r.get("scope", "")).startswith("conditional")]
            self.assertEqual(len(uncond), 1, rej)
            self.assertEqual(len(cond), 1, rej)


if __name__ == "__main__":
    unittest.main()
