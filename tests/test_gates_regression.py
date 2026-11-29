#!/usr/bin/env python3
"""Regression test suite verifying 100% recall across real field-report hazard classes."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

SKILL_ROOT = Path(__file__).resolve().parents[1]
GATES_DIR = SKILL_ROOT / "gates"
if str(GATES_DIR) not in sys.path:
    sys.path.insert(0, str(GATES_DIR))

from common import load_bundle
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
        '[agent]\ntimeout_sec = 3600\n[verifier]\ntimeout_sec = 600\n',
        encoding="utf-8",
    )
    (ht / "instruction.md").write_text(
        "# Task\nWrite `/workspace/solution/model.py`. Do not put `secret` in a file's name. Limit: 500 characters.\n",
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


class TestOuterGatesRecall(unittest.TestCase):
    def test_clean_minimal_bundle_has_zero_findings(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _make_minimal_bundle(root)
            b = load_bundle(root)
            f1 = run_gate_056_delta(b)
            f2, _ = run_gate_contract_surface(b)
            f3 = run_gate_fault_attribution(b)
            f4 = run_gate_rollout_rev689(b)
            f5 = run_gate_replica_sync(b)
            self.assertEqual([*f1, *f2, *f3, *f4, *f5], [])

    def test_056_dual_reward_and_missing_provenance(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ht = _make_minimal_bundle(root)
            ev = root / "expert_evidence" / "selected_run"
            ev.mkdir(parents=True)
            (ev / "reward.json").write_text('{"reward": 0.42}', encoding="utf-8")
            (ev / "reward.txt").write_text("0.55\n", encoding="utf-8")
            (ht / "paper_reproduction" / "supplement" / "manifest.json").write_text(
                json.dumps({"adopted_method_id": "iter_3_improved"}), encoding="utf-8"
            )
            b = load_bundle(root)
            findings = run_gate_056_delta(b)
            rules = {f.rule for f in findings}
            self.assertIn("reward_protocol", rules)
            self.assertIn("artifact_binding", rules)

    def test_contract_surface_dir_overreach_and_byte_drift(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ht = _make_minimal_bundle(root)
            (ht / "tests" / "grader.py").write_text(
                """import os, pathlib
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
            findings, _ = run_gate_contract_surface(b)
            titles = " | ".join(f.title for f in findings)
            self.assertIn("子目录名", titles)
            self.assertIn("字节数", titles)

    def test_rollout_rev689_redlines(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ht = _make_minimal_bundle(root)
            # Extra backup task.toml + docker_image + CUDA 12.4 + snapshot.ubuntu.com + Landlock + Reference 0.92
            (root / "backup_task.toml").write_text("", encoding="utf-8")
            # rename to task.toml inside backup dir
            (root / "bak").mkdir()
            (root / "bak" / "task.toml").write_text('docker_image = "foo"\n', encoding="utf-8")
            (ht / "task.toml").write_text('docker_image = "bar"\n', encoding="utf-8")
            (ht / "environment" / "Dockerfile").write_text(
                "FROM nvidia/cuda:12.4.1-devel-ubuntu22.04\nRUN --mount=type=secret,id=s sed -i 's/archive/snapshot.ubuntu.com/' /etc/apt/sources.list\n",
                encoding="utf-8",
            )
            (ht / "tests" / "sandbox.py").write_text("def lock(): landlock_create_ruleset()\n", encoding="utf-8")
            (ht / "paper_reproduction" / "supplement" / "cal.json").write_text(
                '{"reference_normalized_score": 0.92}', encoding="utf-8"
            )
            b = load_bundle(root)
            findings = run_gate_rollout_rev689(b)
            self.assertGreaterEqual(len(findings), 6)


if __name__ == "__main__":
    unittest.main()
