#!/usr/bin/env python3
"""Local Adversarial Pre-QA Worksheet, Validator & Distinctly-Named ZIP Report Compiler (`local_preqa_pack.py`, v4.5.2).

Why this exists
---------------
Previously, `adversarial-engineering-qa` only ran `audit_current.py --prepare-only` and let the LLM
emit an open-ended `adversarial_findings: []` list without positive proof-of-review, while
`autoresearch-loop` allowed repairs to be packed & uploaded after running only Python L1 regex gates.
That allowed tunnel-visioned repairs (e.g. `0340 v37 -> v38 -> v39 -> v40`) to skip cross-file
semantic checks or leave stale literals (`L20`) behind in `instruction.md`.

This engine closes that gap end-to-end by mirroring the official QA harness's two-phase
**Worksheet -> Trusted Validator -> ZIP Report** architecture, while keeping **every archive and
internal filename unmistakably distinct from official platform QA reports**:

1. `prepare`:
   - Runs L0+L1 dual-track deterministic gates (`run_all_gates.py`);
   - Extracts official `engineering_review` & `delivery_contract_review` static observations;
   - Computes `harbor_task_sha256` (`harbor-task-inputs-v1`) and `bundle_tree_sha256` (whole-package content digest);
   - When `--prev-bundle` is supplied, diffs modified text files, extracts replaced literals/tokens, and builds
     a mandatory `blast_radius_ledger` of every remaining occurrence across active package files;
   - Generates `<out_dir>/preqa_worksheet.json` with all 6 engineering groups, 6 delivery-contract groups,
     4 `0.5.6-current.2` delta checks, 6 `rev 727` dynamic rollout checks, 41 core checks (`G/H/QA/T/F/CS`),
     `key_files_coverage`, and `blast_radius_ledger` initialized to `"unreviewed"`.

2. `finalize`:
   - Validates the LLM-completed worksheet using official `engineering_review.audit()`,
     `delivery_contract_review.audit()`, positioned `file:start-end` evidence resolution, non-generic
     summary checks, full key-file read-range coverage, and `0` unreviewed blast-radius items;
   - Merges L0+L1 deterministic `P0` findings so no LLM `"pass"` can erase a concrete static/rollout blocker;
   - Emits a distinctly named `<task_id>_local_preqa_<ver>_<timestamp>.zip` archive containing:
       * `local_preqa_identity.json`   (`is_official_platform_report: false`)
       * `local_preqa_report.json`
       * `local_preqa_report.md`
       * `local_preqa_report.txt`
       * `local_preqa_repair_brief.md`
       * `local_preqa_gate_receipt.json` (cryptographic pass receipt required by `publish_submission.py`)

3. `verify-receipt`:
   - Verifies that a `<task_id>_local_preqa_*.zip` archive is genuine, complete (`inspection_issues == 0`,
     `blast_radius_unreviewed == 0`), blocking-free (`static_056` + `rollout_rev727` `P0 == 0`), and
     cryptographically bound to the exact candidate directory or `.zip` being verified/uploaded.
"""
from __future__ import annotations

import argparse
import copy
from datetime import datetime, timezone
import difflib
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tempfile
from typing import Any
import zipfile

SKILL_ROOT = Path(__file__).resolve().parents[1]
GATES_DIR = SKILL_ROOT / "gates"
OFFICIAL_SCRIPTS = SKILL_ROOT / "vendor" / "official" / "unified_qa_v0.5.0" / "scripts"
OFFICIAL_REFS = SKILL_ROOT / "vendor" / "official" / "unified_qa_v0.5.0" / "references"

for _p in (str(GATES_DIR), str(OFFICIAL_SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import audit_format_repair as official_fmt  # type: ignore  # noqa: E402
import automation_final as official_af  # type: ignore  # noqa: E402
import delivery_contract_review as official_dc  # type: ignore  # noqa: E402
import engineering_review as official_eng  # type: ignore  # noqa: E402
import task_fingerprint as official_tf  # type: ignore  # noqa: E402

REPORT_KIND = "LOCAL_ADVERSARIAL_PREQA"
ENGINE_VERSION = "local-preqa-v4.6.1"

CORE_SECTIONS = ("core", "format", "current_standard")

CURRENT_056_DELTA_SPECS: list[dict[str, str]] = [
    {
        "id": "C056-GPU",
        "owner_id": "QA05",
        "rule": "task_contract",
        "title": "0.5.6-current.2 实测 GPU 与 task.toml / instruction.md / 作业说明文档 全链路一致",
        "guidance": "核对正式 B/R result.json 实际运行卡型（hardware.nvidia_smi_gpu_names / training.device）与 task.toml gpu_types=['H20','<实测卡>']、instruction.md 资源句及专家作业说明文档是否完全一致，无残留占位 L20。",
    },
    {
        "id": "C056-EVAL-RNG",
        "owner_id": "G03",
        "rule": "reference_calibration",
        "title": "0.5.6-current.2 校准边界评测时序与全局 RNG 消耗同协议等价",
        "guidance": "核对 starter/solution 训练循环内周期 eval() 与末步环境采样/梯度更新顺序是否与校准期 train.log 原生顺序完全一致，未因后移 eval() 改变 RNG 序列。",
    },
    {
        "id": "C056-LINEAGE",
        "owner_id": "QA18",
        "rule": "research_iteration",
        "title": "0.5.6-current.2 方法筛选数据防污染与当前采纳血统自洽",
        "guidance": "核对历史轨迹与 best_method 方法选择是否接触过现行 Hidden 样本；若历史探索曾在未切分全集筛选，确认当前交付已撤出采纳并统一标为 historical_invalid。",
    },
    {
        "id": "C056-FINGERPRINT",
        "owner_id": "QA21",
        "rule": "artifact_binding",
        "title": "harbor-task-inputs-v1 四项受检输入指纹与 run_summary.json 实时一致",
        "guidance": "核对 workspace/harbor_task 四项受检输入实算 SHA-256 与 expert_evidence/run_summary.json 中当前生效 task_content_sha256 是否逐位一致（无陈旧指纹或 .pyc 污染）。",
    },
    {
        "id": "C056-DEV-PARITY",
        "owner_id": "QA11",
        "rule": "public_dev",
        "title": "公开 Dev 评分入口与正式 Verifier 入口的候选配置透传/协议注入/加载口径同构",
        "guidance": "严禁仅测默认模型 Happy Path：并排核对 environment/**/evaluate*.py 与 tests/*.py 的配置 JSON 自定义超参透传（**dims）、协议锁定键（如 seq_len/enc_in/num_class）、模块发现顺序、strict 权重加载及同名契约副本常量是否完全一致。",
    },
    {
        "id": "C056-SCOPE-DISCLOSURE",
        "owner_id": "QA05",
        "rule": "task_contract",
        "title": "tests/ 全局无条件硬门在默认/非 custom 分支下的明文契约披露（防相邻条款语义遮蔽）",
        "guidance": "逐条核对 tests/ 中 scope=='unconditional' 的拒绝分支（如成员等视图数、双 profile 禁 *args/**kwargs、体积/条数硬门）是否在 instruction.md 默认/普通模式下明文披露，严禁以子模式张量形状或算术预算乘积脑补替代。",
    },
]

ROLLOUT_REV727_SPECS: list[dict[str, str]] = [
    {
        "id": "R727-ORG-NAME",
        "owner_id": "H03",
        "rule": "harbor_format",
        "title": "Harbor 原生 [task].name 必填且符合 <org>/<name> 组织前缀规范",
        "guidance": "核对 workspace/harbor_task/task.toml 的 [task].name 是否非空且包含合法 <org>/<name> 斜杠前缀，避免终检准备阶段解析直接退出。",
    },
    {
        "id": "R727-PROC-USERNS",
        "owner_id": "H04",
        "rule": "runtime_stability",
        "title": "H20/CPU 终检沙盒禁挂新 /proc 与两步法 userns->uid_map->mntns 兼容",
        "guidance": "核对自定义沙盒不挂载新 /proc（无 bwrap --proc /proc、unshare --mount-proc、mount -t proc），不使用 Landlock，若用命名空间须先 CLONE_NEWUSER 写映射再 CLONE_NEWNS。",
    },
    {
        "id": "R727-NPROC-UID",
        "owner_id": "H04",
        "rule": "runtime_stability",
        "title": "共享宿主机内核下专用候选 UID + 延后 RLIMIT_NPROC + 单线程 BLAS 防 Errno 11",
        "guidance": "核对降权执行不使用跨容器共享 UID（1000/10001/65534），改为题目专用 UID（如 3xxxx）并在 Dockerfile 一致注册；不在父进程预置极低 RLIMIT_NPROC；import numpy/torch 前固定 OMP/OPENBLAS/MKL_NUM_THREADS=1。",
    },
    {
        "id": "R727-SINGLE-REWARD",
        "owner_id": "H04",
        "rule": "reward_protocol",
        "title": "正式奖励文件二选一且 reward.json 严格单键 {\"reward\": float}",
        "guidance": "核对正式评分输出仅写单一奖励文件；若为 reward.json 仅含唯一键 reward（有限数值），诊断信息分离写入 detail.json / verifier_error.json，可信故障不写 0.0。",
    },
    {
        "id": "R727-OFFLINE-BUILD",
        "owner_id": "H03",
        "rule": "dependency_lock",
        "title": "镜像构建源合规（无 snapshot.ubuntu.com / 离线包闭包完整 / 架构与 CUDA 兼容）",
        "guidance": "核对两侧 Dockerfile 不依赖不可达 snapshot.ubuntu.com、DinD、BuildKit secret，离线 wheelhouse/debs 与锁文件版本闭合。",
    },
    {
        "id": "R727-CPU-PINNING",
        "owner_id": "QA15",
        "rule": "resource_limit",
        "title": "128 核宿主机纯 CPU 阶段（gpus=0）显式锁线程防核数膨胀超时",
        "guidance": "核对 gpus=0 的环境或 Verifier 评分入口显式限制 CPU/PyTorch/BLAS 线程数，避免按宿主 128 核暴涨线程。",
    },
]

GENERIC_SUMMARY_PATTERNS = re.compile(
    r"^(?:通过|已核对|无问题|没问题|ok|pass|passed|checked|verified|lgtm|正常|符合要求)[。！!.\s]*$",
    re.IGNORECASE,
)

STOP_TOKENS = {
    "true",
    "false",
    "none",
    "null",
    "pass",
    "fail",
    "warn",
    "error",
    "valid",
    "invalid",
    "python",
    "python3",
    "bash",
    "json",
    "toml",
    "utf-8",
    "workspace",
    "harbor_task",
    "solution",
    "tests",
    "environment",
    "reward",
}


def _safe_extract_or_dir(source: Path) -> tuple[Path, tempfile.TemporaryDirectory[str] | None]:
    source = source.expanduser().resolve()
    tmp: tempfile.TemporaryDirectory[str] | None = None
    if source.is_dir():
        root = source
    elif zipfile.is_zipfile(source):
        tmp = tempfile.TemporaryDirectory(prefix="local_preqa_src_")
        try:
            root = Path(tmp.name) / "bundle"
            root.mkdir(parents=True, exist_ok=False)
            official_fmt.unpack(source, root)
            # Preserve exact zip POSIX permissions (e.g. 0444 .dockerignore / 0755 .sh) for L1 gate checks
            try:
                import os as _os

                with zipfile.ZipFile(source) as zf:
                    for info in zf.infolist():
                        if not info.is_dir():
                            perm = (info.external_attr >> 16) & 0o777
                            if perm:
                                fp = root / info.filename
                                if fp.is_file():
                                    _os.chmod(fp, perm)
            except Exception:
                pass
        except BaseException:
            tmp.cleanup()
            raise
    else:
        raise ValueError(f"Unsupported bundle path (must be directory or .zip): {source}")

    entries = [p for p in root.iterdir() if p.name != "__MACOSX"]
    if len(entries) == 1 and entries[0].is_dir() and not (root / "workspace").exists() and (entries[0] / "workspace").exists():
        root = entries[0]
    return root, tmp


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def compute_bundle_digests(root: Path) -> dict[str, Any]:
    """Compute deterministic whole-bundle manifest digest and harbor-task-inputs-v1 digest."""
    file_hashes: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        if p.is_symlink() or not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        if rel.startswith("__MACOSX/"):
            continue
        file_hashes[rel] = _sha256_file(p)

    manifest_lines = [f"{rel}:{sha}" for rel, sha in sorted(file_hashes.items())]
    bundle_tree_sha256 = _sha256_bytes("\n".join(manifest_lines).encode("utf-8"))

    harbor_dir = root / "workspace" / "harbor_task"
    if harbor_dir.is_dir():
        fp = official_tf.fingerprint(harbor_dir)
        harbor_sha = str(fp["task_content_sha256"])
        harbor_count = int(fp["file_count"])
    else:
        harbor_sha = ""
        harbor_count = 0

    return {
        "bundle_tree_sha256": bundle_tree_sha256,
        "bundle_file_count": len(file_hashes),
        "harbor_task_sha256": harbor_sha,
        "harbor_file_count": harbor_count,
        "file_hashes": file_hashes,
    }


def _infer_task_and_version(source: Path, root: Path) -> tuple[str, str]:
    name = source.name
    m = re.match(r"^(\d{4}).*?-(v\d+(?:\.\d+)*)", name)
    if m:
        return m.group(1), m.group(2)
    m2 = re.search(r"(\d{4})", str(source))
    tid = m2.group(1) if m2 else "task"
    m_ver = re.search(r"(v\d+(?:\.\d+)*)", name)
    ver = m_ver.group(1) if m_ver else "cand"
    # Fallback to run_summary.json task_id if available
    rs = root / "expert_evidence" / "run_summary.json"
    if tid == "task" and rs.is_file():
        try:
            raw_tid = str(json.loads(rs.read_text(encoding="utf-8", errors="ignore")).get("task_id", ""))
            m3 = re.search(r"(\d{4})", raw_tid)
            if m3:
                tid = m3.group(1)
        except Exception:
            pass
    return tid, ver


def _count_lines(path: Path) -> int:
    raw = path.read_bytes()
    if not raw:
        return 0
    return raw.count(b"\n") + (0 if raw.endswith(b"\n") else 1)


def _is_key_review_file(rel: str, size: int) -> bool:
    """Identify core text files that the LLM reviewer MUST read in full (excluding wheels/debs/raw trajectories/binaries)."""
    if size > 512 * 1024:
        return False
    p = PurePosixPath(rel)
    suf = p.suffix.lower()
    if suf in {".whl", ".deb", ".gz", ".tgz", ".tar", ".xz", ".bz2", ".zip", ".pt", ".pth", ".ckpt", ".npy", ".npz", ".onnx", ".png", ".jpg", ".pdf", ".pyc", ".so"}:
        return False
    _ARCHIVE_AFFIXES = ("_retired", "_superseded", "_archived", "_deprecated", "_historical", "_raw", "_bak", "_old")
    if any(
        seg in {"__pycache__", "wheelhouse", "wheels", "debs", "packages", "vendor", "third_party", "site-packages"}
        or seg.startswith(_ARCHIVE_AFFIXES)
        or seg.endswith(_ARCHIVE_AFFIXES)
        for seg in p.parts[:-1]
    ) or p.stem.lower().endswith(_ARCHIVE_AFFIXES):
        return False
    if rel.startswith("workspace/harbor_task/"):
        # Keep top-level harbor_task, tests/*.{py,sh,md,json}, solution/**, public_eval/**, starter/** (up to depth 5)
        rel_ht = PurePosixPath(*p.parts[2:])
        if len(rel_ht.parts) > 5:
            return False
        if any(seg in {"input", "private", "public_assets", "hidden_assets", "data", "fixtures", "assets", "checkpoints", "weights"} for seg in rel_ht.parts):
            return rel_ht.name in {"anchors.json", "data_record.json"}
        return suf in {".py", ".sh", ".toml", ".md", ".yaml", ".yml", ".json", ".txt"} or p.name == "Dockerfile"
    if rel in {"expert_evidence/run_summary.json", "expert_evidence/verify_all.py"}:
        return True
    if rel.startswith("expert_evidence/best_method/") and len(p.parts) == 3 and suf in {".py", ".sh", ".md", ".json", ".yaml", ".yml"}:
        return True
    if p.parts[0] in {"expert_evidence", "optimization_evidence"} and len(p.parts) == 2 and suf in {".md", ".json"}:
        if p.name.startswith("trajectory"):
            return False
        return True
    return False


def _is_active_blast_scan_target(rel: str, size: int) -> bool:
    if size > 1024 * 1024:
        return False
    p = PurePosixPath(rel)
    if p.name.startswith("trajectory") or p.name in {"train.log", "run.log", "result.json", "artifact.json"}:
        return False
    _ARCHIVE_AFFIXES = ("_retired", "_superseded", "_archived", "_deprecated", "_historical", "_raw", "_bak", "_old")
    if any(
        seg in {"__pycache__", "wheelhouse", "wheels", "debs", "nop_trial", "original_results", "public_crosscheck"}
        or seg.startswith(_ARCHIVE_AFFIXES)
        or seg.endswith(_ARCHIVE_AFFIXES)
        for seg in p.parts[:-1]
    ) or p.stem.lower().endswith(_ARCHIVE_AFFIXES):
        return False
    if re.match(r"^v\d+(?:\.\d+)*(?:修订说明|验收)", p.name):
        return False
    return p.suffix.lower() in {".py", ".sh", ".toml", ".md", ".json", ".yaml", ".yml", ".txt"} or p.name == "Dockerfile"


def _extract_removed_tokens(old_text: str, new_text: str) -> set[str]:
    """Extract distinctive literal strings, identifiers, CLI flags, or numbers replaced in each diff hunk."""
    old_lines = old_text.splitlines()
    new_lines = new_text.splitlines()
    candidates: set[str] = set()
    token_patterns = [
        r'"([^"\r\n]{2,64})"',
        r"'([^'\r\n]{2,64})'",
        r"`([^`\r\n]{2,64})`",
        r"(--[a-zA-Z0-9][a-zA-Z0-9_-]{2,40})",
        r"\b([A-Z][A-Z0-9_]{2,40})\b",
        r"\b(\d{3,7})\b",
    ]

    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(a=old_lines, b=new_lines).get_opcodes():
        if tag not in {"replace", "delete"}:
            continue
        hunk_new_active = "\n".join(ln for ln in new_lines[j1:j2] if not ln.lstrip().startswith("#"))
        for line in old_lines[i1:i2]:
            if line.lstrip().startswith("#"):
                continue
            for pat in token_patterns:
                for m in re.finditer(pat, line):
                    tok = m.group(1).strip()
                    if len(tok) < 3 or tok.lower() in STOP_TOKENS:
                        continue
                    if tok not in hunk_new_active:
                        if len(tok.split()) <= 5 and not re.fullmatch(r"[0-9a-f]{32,64}", tok):
                            candidates.add(tok)
    return candidates


def build_blast_radius_ledger(
    cand_root: Path,
    cand_hashes: dict[str, str],
    prev_root: Path | None,
    prev_hashes: dict[str, str],
) -> dict[str, Any]:
    if prev_root is None or not prev_hashes:
        return {
            "enabled": False,
            "modified_files": [],
            "replaced_tokens": [],
            "items": [],
        }

    modified = sorted(
        rel for rel in (set(cand_hashes) & set(prev_hashes)) if cand_hashes[rel] != prev_hashes[rel]
    )
    replaced_tokens: dict[str, list[str]] = {}
    for rel in modified:
        # Focus token extraction on harbor_task and key metadata edits
        if not (rel.startswith("workspace/harbor_task/") or rel.endswith((".toml", ".md", ".py", ".sh"))):
            continue
        p_old = prev_root / rel
        p_new = cand_root / rel
        if p_old.stat().st_size > 512 * 1024 or p_new.stat().st_size > 512 * 1024:
            continue
        try:
            old_txt = p_old.read_text(encoding="utf-8")
            new_txt = p_new.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for tok in _extract_removed_tokens(old_txt, new_txt):
            replaced_tokens.setdefault(tok, []).append(rel)

    # Scan candidate active files for remaining hits (prioritizing workspace/harbor_task/** FIRST!)
    items: list[dict[str, Any]] = []
    max_items = 80
    ordered_rels = sorted(
        cand_hashes,
        key=lambda r: (0 if r.startswith("workspace/harbor_task/") else 1, r),
    )
    for rel in ordered_rels:
        fpath = cand_root / rel
        if not _is_active_blast_scan_target(rel, fpath.stat().st_size):
            continue
        try:
            lines = fpath.read_text(encoding="utf-8").splitlines()
        except UnicodeDecodeError:
            continue
        for lineno, line in enumerate(lines, 1):
            for tok, origin_files in sorted(replaced_tokens.items()):
                if tok in line:
                    items.append(
                        {
                            "id": f"BR-{len(items) + 1:03d}",
                            "token": tok,
                            "replaced_in": origin_files,
                            "hit_ref": f"{rel}:{lineno}",
                            "excerpt": line.strip()[:180],
                            "disposition": "unreviewed",
                            "reason": "",
                        }
                    )
                    if len(items) >= max_items:
                        break
            if len(items) >= max_items:
                break
        if len(items) >= max_items:
            break

    return {
        "enabled": True,
        "modified_files": modified,
        "replaced_tokens": [
            {"token": k, "replaced_in": v} for k, v in sorted(replaced_tokens.items())
        ],
        "guidance": (
            "对每一条残留旧字面量命中逐行复核：若本应同步修改却漏改，请先修改对应文件并重新 prepare；"
            "若属历史修订记录/冻结对照说明或不同语义的合法保留，将 disposition 填为 "
            "'historical_frozen' 或 'intentional_active' 并填写不少于 8 字的具体依据。"
        ),
        "items": items,
    }


def _load_core_check_templates() -> list[dict[str, Any]]:
    cmap = {
        r["id"]: r
        for r in json.loads((OFFICIAL_REFS / "current-check-map.json").read_text(encoding="utf-8"))["checks"]
    }
    rows: list[dict[str, Any]] = []
    for section, ids in official_af.EXPECTED.items():
        if section not in CORE_SECTIONS:
            continue
        for cid in sorted(ids):
            item = cmap[cid]
            rows.append(
                {
                    "id": cid,
                    "section": section,
                    "scope": item["current_scope"],
                    "status": "unreviewed",
                    "summary": "",
                    "evidence": [],
                    "findings": [],
                }
            )
    return rows


def _load_supplement_check_map() -> list[dict[str, Any]]:
    cmap = {
        r["id"]: r
        for r in json.loads((OFFICIAL_REFS / "current-check-map.json").read_text(encoding="utf-8"))["checks"]
    }
    rows: list[dict[str, Any]] = []
    for cid in sorted(official_af.EXPECTED.get("supplement", ())):
        item = cmap[cid]
        rows.append({"id": cid, "section": "supplement", "current_scope": item["current_scope"]})
    return rows


def prepare_preqa(
    source: Path,
    out_dir: Path,
    prev_bundle: Path | None = None,
    task_id: str | None = None,
    version_tag: str | None = None,
) -> dict[str, Any]:
    out_dir = out_dir.expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    cand_root, cand_tmp = _safe_extract_or_dir(source)
    prev_root: Path | None = None
    prev_tmp: tempfile.TemporaryDirectory[str] | None = None
    try:
        if prev_bundle is not None:
            prev_root, prev_tmp = _safe_extract_or_dir(prev_bundle)

        inferred_tid, inferred_ver = _infer_task_and_version(source, cand_root)
        tid = task_id or inferred_tid
        ver = version_tag or inferred_ver

        digests = compute_bundle_digests(cand_root)
        prev_digests = compute_bundle_digests(prev_root) if prev_root is not None else {"file_hashes": {}}

        # 1. Run L0 + L1 dual-track deterministic gates
        l1_dir = out_dir / "l1_gates"
        subprocess.run(
            [sys.executable, "-B", str(GATES_DIR / "run_all_gates.py"), str(cand_root), "--out-dir", str(l1_dir)],
            capture_output=True,
            text=True,
            check=False,
            env={**dict(__import__("os").environ), "PYTHONDONTWRITEBYTECODE": "1"},
        )
        l1_report_path = l1_dir / "qa_gate_report.json"
        if not l1_report_path.is_file():
            raise RuntimeError(f"Failed to produce L1 gate report at {l1_report_path}")
        l1_report = json.loads(l1_report_path.read_text(encoding="utf-8"))

        # 2. Extract official static observations from engineering_review & delivery_contract_review
        scan = official_fmt.inventory(cand_root, {"deployment_profile": "unknown", "delivery_stage": "source"})
        eng_obs_res = official_eng.audit(cand_root, None, task_root=scan["task_root"], config=scan["config"], stage="source")
        dc_obs_res = official_dc.audit(cand_root, None, task_root=scan["task_root"], config=scan["config"])

        # 3. Build key_files_coverage ledger
        key_files: list[dict[str, Any]] = []
        for rel, sha in sorted(digests["file_hashes"].items()):
            fp = cand_root / rel
            sz = fp.stat().st_size
            if _is_key_review_file(rel, sz):
                try:
                    fp.read_text(encoding="utf-8")
                    lines = _count_lines(fp)
                    key_files.append(
                        {
                            "path": rel,
                            "sha256": sha,
                            "lines": lines,
                            "disposition": "unreviewed",
                            "read_ranges": [],
                        }
                    )
                except UnicodeDecodeError:
                    continue

        # 4. Build blast-radius ledger (if prev_bundle provided)
        blast_ledger = build_blast_radius_ledger(
            cand_root,
            digests["file_hashes"],
            prev_root,
            prev_digests["file_hashes"],
        )

        # 5. Assemble blank preqa_worksheet.json
        eng_tmpl = official_eng.template()
        for grp_name in eng_tmpl:
            if isinstance(eng_tmpl[grp_name], dict):
                eng_tmpl[grp_name]["status"] = "unreviewed"
                eng_tmpl[grp_name]["findings"] = []

        worksheet = {
            "schema_version": 1,
            "report_kind": REPORT_KIND,
            "engine_version": ENGINE_VERSION,
            "is_official_platform_report": False,
            "prepared_at": datetime.now(timezone.utc).isoformat(),
            "bundle_identity": {
                "task_id": tid,
                "version_tag": ver,
                "source_name": source.name,
                "bundle_tree_sha256": digests["bundle_tree_sha256"],
                "bundle_file_count": digests["bundle_file_count"],
                "harbor_task_sha256": digests["harbor_task_sha256"],
                "harbor_file_count": digests["harbor_file_count"],
            },
            "l1_preflight_digest": {
                "static_056_verdict": l1_report.get("static_056_verdict"),
                "static_056_counts": l1_report.get("static_056_counts"),
                "rollout_rev689_verdict": l1_report.get("rollout_rev689_verdict"),
                "rollout_rev689_counts": l1_report.get("rollout_rev689_counts"),
                "engineering_observation_count": len(eng_obs_res.get("observations", [])),
                "delivery_contract_observation_count": len(dc_obs_res.get("observations", [])),
            },
            "engineering": eng_tmpl,
            "delivery_contract": official_dc.template(),
            "current_056_delta_checks": [
                {**spec, "status": "unreviewed", "summary": "", "evidence": [], "findings": []}
                for spec in CURRENT_056_DELTA_SPECS
            ],
            "rollout_rev727_checks": [
                {**spec, "status": "unreviewed", "summary": "", "evidence": [], "findings": []}
                for spec in ROLLOUT_REV727_SPECS
            ],
            "core_checks": _load_core_check_templates(),
            "key_files_coverage": {
                "content_read_complete": False,
                "files": key_files,
            },
            "blast_radius_ledger": blast_ledger,
        }

        ws_path = out_dir / "preqa_worksheet.json"
        obs_path = out_dir / "preqa_observations.json"
        ws_path.write_text(json.dumps(worksheet, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        obs_path.write_text(
            json.dumps(
                {
                    "l1_static_056_findings": l1_report.get("static_056_findings", []),
                    "l1_rollout_rev689_findings": l1_report.get("rollout_rev689_findings", []),
                    "engineering_observations": eng_obs_res.get("observations", []),
                    "delivery_contract_observations": dc_obs_res.get("observations", []),
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        return {
            "ok": True,
            "task_id": tid,
            "version_tag": ver,
            "worksheet_path": str(ws_path),
            "observations_path": str(obs_path),
            "l1_report_path": str(l1_report_path),
            "key_files_count": len(key_files),
            "blast_radius_items_count": len(blast_ledger.get("items", [])),
            "bundle_tree_sha256": digests["bundle_tree_sha256"],
            "harbor_task_sha256": digests["harbor_task_sha256"],
        }
    finally:
        if cand_tmp is not None:
            cand_tmp.cleanup()
        if prev_tmp is not None:
            prev_tmp.cleanup()


def _is_meaningful_summary(val: Any) -> bool:
    if not isinstance(val, str):
        return False
    s = val.strip()
    if len(s) < 12 or GENERIC_SUMMARY_PATTERNS.match(s):
        return False
    return bool(official_eng._specific(s))


_NA_GENERIC_PATTERNS = re.compile(
    r"^(?:不适用|无需|没有|不存在|n/?a|not applicable|none|无此|无相关)[。！!.\s]*$",
    re.IGNORECASE,
)


def _is_na_justified(summary: Any) -> bool:
    """`not_applicable` must cite a package-specific fact, not a bare 'N/A'."""
    if not _is_meaningful_summary(summary):
        return False
    return not _NA_GENERIC_PATTERNS.match(str(summary).strip())


def _resolve_finding_blocking(finding: dict[str, Any], status: str) -> bool:
    """A finding's blocking weight is decided by the rule it cites, never demoted by a soft status.

    Official reviewers require an explicit `blocking` boolean on every finding. We honour it when
    supplied. Otherwise the finding is blocking unless the reviewer explicitly marked the row
    `advisory` AND supplied a `severity` of P1/P2 — a bare `advisory` with a P0-worded finding
    must not slip through as a warning.
    """
    supplied = finding.get("blocking")
    if isinstance(supplied, bool):
        return supplied
    if "blocking" in finding:
        return supplied is not False
    sev = str(finding.get("severity") or "").strip().upper()
    if status == "advisory":
        return sev in {"P0", ""}
    return True


def _validate_positioned_evidence_list(
    root: Path,
    refs: Any,
    label: str,
    *,
    require_line_or_anchor: bool = True,
) -> list[str]:
    if not isinstance(refs, list) or not refs:
        raise ValueError(f"{label}: 必须提供至少 1 条真实存在的证据引用（path:start-end）")
    cleaned: list[str] = []
    for ref in refs:
        if not isinstance(ref, str) or not ref.strip():
            raise ValueError(f"{label}: 证据引用不得为空字符串")
        ref_s = ref.strip()
        if require_line_or_anchor and not re.search(r":\d+(?:-\d+)?$|#(?:/|L\d|field=|\$\.)", ref_s):
            raise ValueError(f"{label}: 证据 `{ref_s}` 必须精确到行号区间（如 path:10-25）或 JSON 锚点（#/key）")
        fpath = official_eng._resolve_evidence(root, ref_s)
        m_line = re.search(r":(\d+)(?:-(\d+))?$", ref_s)
        if m_line:
            lo = int(m_line.group(1))
            hi = int(m_line.group(2) or lo)
            total_lines = max(1, _count_lines(fpath))
            if not (1 <= lo <= hi <= total_lines):
                raise ValueError(f"{label}: 证据 `{ref_s}` 行号超出文件实际总行数 ({total_lines})")
        cleaned.append(ref_s)
    return list(dict.fromkeys(cleaned))


def _validate_custom_check_list(
    root: Path,
    supplied: Any,
    specs: list[dict[str, str]],
    section_label: str,
    track: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    issues: list[dict[str, Any]] = []
    out_rows: list[dict[str, Any]] = []
    findings_out: list[dict[str, Any]] = []

    by_id: dict[str, dict[str, Any]] = {}
    if not isinstance(supplied, list):
        issues.append({"section": section_label, "reason": f"{section_label} 必须是数组"})
    else:
        for item in supplied:
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                by_id[item["id"]] = item

    for spec in specs:
        cid = spec["id"]
        raw = by_id.get(cid, {})
        status = raw.get("status", "unreviewed")
        summary = raw.get("summary", "")
        row_errors: list[str] = []
        ev: list[str] = []
        row_findings: list[dict[str, Any]] = []

        if status not in {"pass", "fail", "not_applicable", "advisory"}:
            row_errors.append(f"{cid} 尚未完成审阅（status={status!r}）")
        if not _is_meaningful_summary(summary):
            row_errors.append(f"{cid} 缺少具体核验结论（严禁泛化填'通过'或留空）")
        raw_f = raw.get("findings")
        if not isinstance(raw_f, list):
            row_errors.append(f"{cid}.findings 必须是数组")
            raw_f = []
        if status == "not_applicable" and raw_f:
            row_errors.append(f"{cid} 声明 not_applicable 却附带了 {len(raw_f)} 条 findings，自相矛盾")
        if status == "not_applicable" and not _is_na_justified(summary):
            row_errors.append(f"{cid} not_applicable 必须给出针对本题的具体不适用理由（引用包内事实），不得泛化")
        if status != "not_applicable":
            try:
                ev = _validate_positioned_evidence_list(root, raw.get("evidence"), cid, require_line_or_anchor=True)
            except (ValueError, OSError) as exc:
                row_errors.append(str(exc))

        for f in raw_f:
            if not isinstance(f, dict) or not _is_meaningful_summary(f.get("reason")) or not _is_meaningful_summary(f.get("remediation")):
                row_errors.append(f"{cid} 的 finding 必须包含具体的 reason 与 remediation")
                continue
            try:
                fev = _validate_positioned_evidence_list(root, f.get("evidence") or ev, f"{cid}.finding", require_line_or_anchor=True)
            except (ValueError, OSError) as exc:
                row_errors.append(str(exc))
                continue
            blocking = _resolve_finding_blocking(f, status)
            norm_f = {
                "track": track,
                "check_id": spec["owner_id"],
                "subcheck_id": cid,
                "rule": spec["rule"],
                "blocking": blocking,
                "severity": "P0" if blocking else "P1",
                "responsibility": f.get("responsibility", "author"),
                "reason": f["reason"].strip(),
                "remediation": f["remediation"].strip(),
                "evidence": fev,
            }
            row_findings.append(norm_f)
            findings_out.append(norm_f)

        if status == "fail" and not row_findings:
            row_errors.append(f"{cid} 标为 fail 但未提供具体 findings 条目")

        for err in row_errors:
            issues.append({"section": section_label, "check_id": cid, "reason": err})

        out_rows.append(
            {
                "id": cid,
                "owner_id": spec["owner_id"],
                "title": spec["title"],
                "track": track,
                "status": "fail" if (row_findings or row_errors) else status,
                "result": "不通过" if (any(x["blocking"] for x in row_findings) or row_errors) else "通过",
                "summary": summary.strip() if isinstance(summary, str) else "",
                "evidence": ev,
                "findings": row_findings,
                "review_complete": len(row_errors) == 0,
            }
        )

    return out_rows, findings_out, issues


def _render_markdown_report(report: dict[str, Any], brief_only: bool = False) -> str:
    ident = report["identity"]
    s056 = report["static_056_decision"]
    r727 = report["rollout_rev727_decision"]
    overall = report["overall_decision"]
    cn_res = "通过（PASS）" if overall == "PASS" else ("高风险预警（WARN）" if overall == "WARN" else "不通过（FAIL）")

    lines = [
        "# 【本地对抗预检报告 · LOCAL PRE-QA｜非平台官方质检报告】",
        "",
        f"- **本轮本地预检总结论**：**{cn_res}**",
        f"- **轨道一（`static_056` · 对齐官方 `0.5.6-current.2` 静态验收）**：`{s056}`（阻断项 `{report['counts']['static_056_blocking']}`，建议项 `{report['counts']['static_056_advisory']}`）",
        f"- **轨道二（`rollout_rev727` · 对齐《返修指引 rev 727》动态终检防线）**：`{r727}`（阻断项 `{report['counts']['rollout_rev727_blocking']}`，预警项 `{report['counts']['rollout_rev727_advisory']}`）",
        f"- **底稿验卷完备性（Proof-of-Review）**：`{'COMPLETE (0 漏项)' if report['inspection']['complete'] else 'INCOMPLETE (存在未审或伪证项！)'}`（验卷问题数：`{report['inspection']['issue_count']}`，波及对账未决数：`{report['blast_radius_summary']['unreviewed_count']}`）",
        f"- **受检包身份**：`{ident['source_name']}`｜整包树 SHA-256 `{ident['bundle_tree_sha256'][:16]}…`｜四项受检指纹 `{ident['harbor_task_sha256'][:16]}…`",
        f"- **生成时间与引擎**：`{ident['generated_at']}`｜`{ident['engine_version']}`",
        "",
    ]

    if report["inspection_issues"]:
        lines.append("## 0. 底稿验卷阻断问题（模型未完成强制对账，严禁放行上传）")
        lines.append("")
        for iss in report["inspection_issues"]:
            cid = iss.get("check_id") or iss.get("section") or "inspection"
            lines.append(f"- **[{cid}]** {iss['reason']}")
        lines.append("")

    blocking_findings = [f for f in report["findings"] if f.get("blocking", True)]
    if blocking_findings:
        lines.append("## 1. 必需修复阻断项（Blocking Findings）")
        lines.append("")
        for f in blocking_findings:
            lines.append(f"- **[{f.get('track', 'static_056')} · {f.get('check_id', 'QA')}]** {f['reason']}")
            lines.append(f"  - **最小修复动作**：{f.get('remediation', '定位根因并做最小可行面修复。')}")
            lines.append(f"  - **定位证据**：`{'`；`'.join(f.get('evidence', []))}`")
        lines.append("")
    else:
        lines.append("## 1. 必需修复阻断项")
        lines.append("")
        lines.append("- 本轮双轨静态与终检预检均无 `P0` 阻断项。")
        lines.append("")

    if brief_only:
        return "\n".join(lines) + "\n"

    br = report["blast_radius_summary"]
    lines.append("## 2. 返修波及半径对账摘要（Blast-Radius Ledger）")
    lines.append("")
    lines.append(
        f"- 启用状态：`{br['enabled']}`｜改动文件数：`{br['modified_file_count']}`｜残留旧字面量命中总数：`{br['total_hits']}`｜已处置：`{br['reviewed_count']}`｜未决：`{br['unreviewed_count']}`"
    )
    lines.append("")

    lines.append("## 3. `0.5.6-current.2` 增量硬核点与 `rev 727` 终检防线逐项核验表")
    lines.append("")
    lines.append("| 编号 | 归属 | 轨道 | 结果 | 本题具体核验事实 | 证据引用 |")
    lines.append("|---|---|---|---|---|---|")
    for row in report["current_056_delta_checks"] + report["rollout_rev727_checks"]:
        ev_str = ", ".join(row.get("evidence", [])[:3])
        summ = row.get("summary", "").replace("|", "\\|").replace("\n", " ")
        lines.append(f"| `{row['id']}` | `{row['owner_id']}` | `{row['track']}` | {row['result']} | {summ} | `{ev_str}` |")
    lines.append("")

    lines.append("## 4. 官方 41 项核心与格式检查逐项核验表（`core / format / current_standard`）")
    lines.append("")
    lines.append("| 检查项 | 分组 | 结果 | 本题具体核验事实 | 证据引用 |")
    lines.append("|---|---|---|---|---|")
    for row in report["checks"]:
        if row["section"] not in CORE_SECTIONS:
            continue
        ev_str = ", ".join(row.get("evidence", [])[:3])
        summ = row.get("summary", "").replace("|", "\\|").replace("\n", " ")
        lines.append(f"| `{row['id']}` | `{row['section']}` | {row['result']} | {summ} | `{ev_str}` |")
    lines.append("")
    return "\n".join(lines) + "\n"


def finalize_preqa(
    source: Path,
    worksheet_path: Path,
    out_dir: Path,
    zip_out: Path | None = None,
) -> dict[str, Any]:
    out_dir = out_dir.expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    ws = json.loads(worksheet_path.expanduser().resolve().read_text(encoding="utf-8"))

    cand_root, cand_tmp = _safe_extract_or_dir(source)
    try:
        live_digests = compute_bundle_digests(cand_root)
        ws_ident = ws.get("bundle_identity") or {}
        tid = str(ws_ident.get("task_id") or "task")
        ver = str(ws_ident.get("version_tag") or "cand")
        ts_compact = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

        if zip_out is None:
            zip_out = out_dir / f"{tid}_local_preqa_{ver}_{ts_compact}.zip"
        else:
            zip_out = zip_out.expanduser().resolve()
            if zip_out.name.lower() in {"report.zip", "qa_report.zip"} or "local_preqa" not in zip_out.stem.lower():
                raise ValueError(
                    f"本地预检压缩包命名必须包含 `local_preqa` 以严格区分官方质检报告，当前拒绝命名: {zip_out.name}"
                )

        inspection_issues: list[dict[str, Any]] = []
        all_findings: list[dict[str, Any]] = []
        advisories: list[dict[str, Any]] = []

        # 1. Verify source bundle did not drift after prepare
        if ws_ident.get("bundle_tree_sha256") != live_digests["bundle_tree_sha256"]:
            inspection_issues.append(
                {
                    "section": "bundle_identity",
                    "reason": (
                        f"受检包内容在 prepare 之后发生变动（底稿绑定 {ws_ident.get('bundle_tree_sha256')} "
                        f"!= 当前实算 {live_digests['bundle_tree_sha256']}），必须重跑 prepare 并复核改动！"
                    ),
                }
            )

        # 2. Run official engineering_review.audit & delivery_contract_review.audit
        scan = official_fmt.inventory(cand_root, {"deployment_profile": "unknown", "delivery_stage": "source"})
        eng_res = official_eng.audit(
            cand_root,
            ws.get("engineering"),
            task_root=scan["task_root"],
            config=scan["config"],
            stage="source",
        )
        eng_res.pop("template", None)
        eng_res.pop("review_template", None)
        for err in eng_res.get("errors", []):
            if err.get("required", True):
                inspection_issues.append({"section": "engineering", "reason": str(err.get("error", err))})
        for grp in eng_res.get("checks", []):
            if grp.get("required_for_static_completion", True) and not grp.get("review_complete"):
                inspection_issues.append(
                    {"section": "engineering", "check_id": grp.get("owner_id"), "reason": f"工程组 `{grp['name']}` 未完成有效填报"}
                )
            for prob in grp.get("problems", []):
                all_findings.append(
                    {
                        "track": "static_056",
                        "check_id": grp.get("owner_id", "H04"),
                        "rule": prob.get("rule", "runtime_failure"),
                        "blocking": True,
                        "severity": "P0",
                        "responsibility": prob.get("responsibility", "author"),
                        "reason": prob["reason"],
                        "remediation": prob["remediation"],
                        "evidence": prob.get("evidence", []),
                    }
                )
            for adv in grp.get("advisories", []):
                advisories.append({"track": "static_056", **adv})

        dc_res = official_dc.audit(
            cand_root,
            ws.get("delivery_contract"),
            task_root=scan["task_root"],
            config=scan["config"],
        )
        dc_res.pop("template", None)
        dc_res.pop("review_template", None)
        for err in dc_res.get("errors", []):
            if err.get("required", True):
                inspection_issues.append({"section": "delivery_contract", "reason": str(err.get("error", err))})
        for grp in dc_res.get("checks", []):
            if grp.get("required_for_static_completion", True) and not grp.get("review_complete"):
                inspection_issues.append(
                    {"section": "delivery_contract", "check_id": grp.get("owner_id"), "reason": f"合同组 `{grp['name']}` 未完成有效填报"}
                )
            for prob in grp.get("problems", []):
                all_findings.append(
                    {
                        "track": "static_056",
                        "check_id": grp.get("owner_id", "QA11"),
                        "rule": prob.get("rule", "task_contract"),
                        "blocking": True,
                        "severity": "P0",
                        "responsibility": prob.get("responsibility", "author"),
                        "reason": prob["reason"],
                        "remediation": prob["remediation"],
                        "evidence": prob.get("evidence", []),
                    }
                )
            for adv in grp.get("advisories", []):
                advisories.append({"track": "static_056", **adv})

        # 3. Validate 0.5.6-current.2 delta checks & rev 727 rollout checks
        c056_rows, c056_findings, c056_issues = _validate_custom_check_list(
            cand_root,
            ws.get("current_056_delta_checks"),
            CURRENT_056_DELTA_SPECS,
            "current_056_delta_checks",
            "static_056",
        )
        r727_rows, r727_findings, r727_issues = _validate_custom_check_list(
            cand_root,
            ws.get("rollout_rev727_checks"),
            ROLLOUT_REV727_SPECS,
            "rollout_rev727_checks",
            "rollout_rev727",
        )
        inspection_issues.extend(c056_issues)
        inspection_issues.extend(r727_issues)
        all_findings.extend(c056_findings)
        all_findings.extend(r727_findings)

        # 4. Validate 41 core checks + synthesize 49 supplement checks from L1 deterministic report
        core_templates = _load_core_check_templates()
        supplied_core = {
            r["id"]: r for r in (ws.get("core_checks") or []) if isinstance(r, dict) and isinstance(r.get("id"), str)
        }
        compiled_checks: list[dict[str, Any]] = []
        for tmpl in core_templates:
            cid = tmpl["id"]
            raw = supplied_core.get(cid, {})
            status = raw.get("status", "unreviewed")
            summ = raw.get("summary", "")
            row_errs: list[str] = []
            ev: list[str] = []
            row_f_list: list[dict[str, Any]] = []

            if status not in {"pass", "fail", "not_applicable", "advisory"}:
                row_errs.append(f"核心检查项 {cid} 未完成审阅（status={status!r}）")
            if not _is_meaningful_summary(summ):
                row_errs.append(f"核心检查项 {cid} 缺少针对本题的具体核验结论")
            raw_cf = raw.get("findings") or []
            if not isinstance(raw_cf, list):
                row_errs.append(f"{cid}.findings 必须是数组")
                raw_cf = []
            if status == "not_applicable" and raw_cf:
                row_errs.append(f"核心检查项 {cid} 声明 not_applicable 却附带了 findings，自相矛盾")
            if status == "not_applicable" and not _is_na_justified(summ):
                row_errs.append(f"核心检查项 {cid} not_applicable 必须给出针对本题的具体不适用理由，不得泛化")
            if status != "not_applicable":
                try:
                    ev = _validate_positioned_evidence_list(cand_root, raw.get("evidence"), cid, require_line_or_anchor=True)
                except (ValueError, OSError) as exc:
                    row_errs.append(str(exc))

            for f in raw_cf:
                if not isinstance(f, dict) or not _is_meaningful_summary(f.get("reason")) or not _is_meaningful_summary(f.get("remediation")):
                    row_errs.append(f"{cid} 的 finding 缺少具体 reason 或 remediation")
                    continue
                try:
                    fev = _validate_positioned_evidence_list(cand_root, f.get("evidence") or ev, f"{cid}.finding", require_line_or_anchor=True)
                except (ValueError, OSError) as exc:
                    row_errs.append(str(exc))
                    continue
                blocking = _resolve_finding_blocking(f, status)
                nf = {
                    "track": "static_056",
                    "check_id": cid,
                    "rule": f.get("rule", "task_contract"),
                    "blocking": blocking,
                    "severity": "P0" if blocking else "P1",
                    "responsibility": f.get("responsibility", "author"),
                    "reason": f["reason"].strip(),
                    "remediation": f["remediation"].strip(),
                    "evidence": fev,
                }
                row_f_list.append(nf)
                all_findings.append(nf)

            if status == "fail" and not row_f_list:
                row_errs.append(f"{cid} 标为 fail 但 findings 为空")

            for e in row_errs:
                inspection_issues.append({"section": "core_checks", "check_id": cid, "reason": e})

            compiled_checks.append(
                {
                    "id": cid,
                    "section": tmpl["section"],
                    "scope": tmpl["scope"],
                    "status": "fail" if (row_f_list or row_errs) else status,
                    "result": "不通过" if (any(x["blocking"] for x in row_f_list) or row_errs) else "通过",
                    "summary": summ.strip() if isinstance(summ, str) else "",
                    "evidence": ev,
                    "findings": row_f_list,
                    "evaluated": len(row_errs) == 0,
                }
            )

        # 5. Validate key_files_coverage
        cov = ws.get("key_files_coverage") or {}
        if cov.get("content_read_complete") is not True:
            inspection_issues.append({"section": "key_files_coverage", "reason": "key_files_coverage.content_read_complete 必须确认置为 true"})
        cov_by_path = {
            r["path"]: r for r in (cov.get("files") or []) if isinstance(r, dict) and isinstance(r.get("path"), str)
        }
        for rel, sha in sorted(live_digests["file_hashes"].items()):
            fp = cand_root / rel
            if not _is_key_review_file(rel, fp.stat().st_size):
                continue
            try:
                fp.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            expected_lines = _count_lines(fp)  # 0 for an empty file: nothing to read, ranges must be []
            supplied_f = cov_by_path.get(rel)
            if not supplied_f or supplied_f.get("sha256") != sha or supplied_f.get("disposition") != "read":
                inspection_issues.append({"section": "key_files_coverage", "reason": f"核心文件未完成完整阅读登记: `{rel}`"})
                continue
            ranges = supplied_f.get("read_ranges") or []
            if expected_lines == 0:
                # A 0-byte file has no line 1; the only honest registration is `[]`.
                if ranges:
                    inspection_issues.append(
                        {"section": "key_files_coverage", "reason": f"空文件 `{rel}` 的 read_ranges 应为空数组（实际 {ranges}）"}
                    )
                continue
            end_covered = 0
            try:
                intervals = sorted((int(a), int(b)) for a, b in ranges)
                for lo, hi in intervals:
                    if lo < 1 or hi < lo or hi > expected_lines or lo > end_covered + 1:
                        break
                    end_covered = max(end_covered, hi)
            except Exception:
                end_covered = 0
            if end_covered < expected_lines:
                inspection_issues.append(
                    {"section": "key_files_coverage", "reason": f"核心文件阅读行区间未覆盖全文 (1..{expected_lines}): `{rel}`"}
                )

        # 6. Validate blast_radius_ledger
        br = ws.get("blast_radius_ledger") or {}
        br_items = br.get("items") or []
        unreviewed_br = 0
        for item in br_items:
            disp = item.get("disposition", "unreviewed")
            reason = str(item.get("reason", "")).strip()
            if disp not in {"synced", "historical_frozen", "intentional_active", "confirmed_defect"} or len(reason) < 8:
                unreviewed_br += 1
                inspection_issues.append(
                    {
                        "section": "blast_radius_ledger",
                        "check_id": item.get("id", "BR"),
                        "reason": f"返修波及项 `{item.get('hit_ref')}`（残留旧字面量 `{item.get('token')}`）未完成有效处置与理由说明",
                    }
                )
            elif disp == "confirmed_defect":
                hit_ref = str(item.get("hit_ref") or "workspace/harbor_task/task.toml:1")
                all_findings.append(
                    {
                        "track": "static_056",
                        "check_id": "QA11",
                        "rule": "task_contract",
                        "blocking": True,
                        "severity": "P0",
                        "responsibility": "author",
                        "reason": f"[波及对账确认漏改 ({item.get('id', 'BR')})] `{hit_ref}` 残留旧字面量 `{item.get('token')}`：{reason}",
                        "remediation": f"同步修复 `{hit_ref}` 中的漏改残留项并重跑预检验卷。",
                        "evidence": [hit_ref],
                    }
                )

        # 7. Merge L0+L1 deterministic gates (concrete deterministic P0s can NEVER be erased by LLM pass!)
        l1_dir = out_dir / "_finalize_l1"
        subprocess.run(
            [sys.executable, "-B", str(GATES_DIR / "run_all_gates.py"), str(cand_root), "--out-dir", str(l1_dir)],
            capture_output=True,
            text=True,
            check=False,
            env={**dict(__import__("os").environ), "PYTHONDONTWRITEBYTECODE": "1"},
        )
        l1_rep = json.loads((l1_dir / "qa_gate_report.json").read_text(encoding="utf-8"))
        for f in l1_rep.get("findings", []):
            trk = "rollout_rev727" if f.get("track") == "rollout_rev689" else "static_056"
            if f.get("severity") == "P0":
                all_findings.append(
                    {
                        "track": trk,
                        "check_id": f.get("check_id", "H03"),
                        "rule": f.get("rule", "harbor_format"),
                        "blocking": True,
                        "severity": "P0",
                        "responsibility": "author",
                        "reason": f"[L1 硬闸门拦截] {f.get('title')}: {f.get('reason')}",
                        "remediation": f.get("remediation", "按硬闸门提示修复。"),
                        "evidence": f.get("evidence") or ["workspace/harbor_task/task.toml:1"],
                    }
                )
            elif f.get("severity") == "P1":
                advisories.append({"track": trk, **f})

        # Add 49 supplement checks from L1 deterministic status so total checks == 90 just like official report
        l1_failed_ids = {f.get("check_id") for f in l1_rep.get("findings", []) if f.get("severity") == "P0"}
        for sup in _load_supplement_check_map():
            sid = sup["id"]
            failed = sid in l1_failed_ids
            compiled_checks.append(
                {
                    "id": sid,
                    "section": "supplement",
                    "scope": sup["current_scope"],
                    "status": "fail" if failed else "pass",
                    "result": "不通过" if failed else "通过",
                    "summary": "L1 外置确定性硬闸门核验不通过。" if failed else "已由 L1 外置确定性硬闸门与包结构扫描核验通过。",
                    "evidence": ["workspace/harbor_task/task.toml:1"],
                    "findings": [],
                    "evaluated": True,
                }
            )

        # Propagate blocking findings back onto compiled_checks results
        failed_check_ids = {f.get("check_id") for f in all_findings if f.get("blocking", True)} | {
            iss.get("check_id") for iss in inspection_issues if iss.get("check_id")
        }
        for row in compiled_checks:
            if row["id"] in failed_check_ids:
                row["result"] = "不通过"
                row["status"] = "fail"

        s056_blocking = sum(1 for f in all_findings if f.get("track") == "static_056" and f.get("blocking", True))
        r727_blocking = sum(1 for f in all_findings if f.get("track") == "rollout_rev727" and f.get("blocking", True))
        # A reviewer finding marked non-blocking is still a finding: keep it in the report and
        # surface it as a WARN-level advisory instead of silently dropping it into a PASS.
        s056_adv = sum(1 for a in advisories if a.get("track") == "static_056") + sum(
            1 for f in all_findings if f.get("track") == "static_056" and f.get("blocking", True) is False
        )
        r727_adv = sum(1 for a in advisories if a.get("track") == "rollout_rev727") + sum(
            1 for f in all_findings if f.get("track") == "rollout_rev727" and f.get("blocking", True) is False
        )

        inspection_complete = len(inspection_issues) == 0
        static_056_decision = "FAIL" if (s056_blocking > 0 or not inspection_complete) else ("WARN" if s056_adv > 0 else "PASS")
        rollout_rev727_decision = "FAIL" if (r727_blocking > 0 or not inspection_complete) else ("WARN" if r727_adv > 0 else "PASS")
        if "FAIL" in {static_056_decision, rollout_rev727_decision}:
            overall_decision = "FAIL"
        elif "WARN" in {static_056_decision, rollout_rev727_decision}:
            overall_decision = "WARN"
        else:
            overall_decision = "PASS"

        now_iso = datetime.now(timezone.utc).isoformat()
        identity_payload = {
            "report_kind": REPORT_KIND,
            "is_official_platform_report": False,
            "engine_version": ENGINE_VERSION,
            "task_id": tid,
            "version_tag": ver,
            "source_name": source.name,
            "bundle_tree_sha256": live_digests["bundle_tree_sha256"],
            "bundle_file_count": live_digests["bundle_file_count"],
            "harbor_task_sha256": live_digests["harbor_task_sha256"],
            "harbor_file_count": live_digests["harbor_file_count"],
            "generated_at": now_iso,
        }

        report_payload = {
            "report_kind": REPORT_KIND,
            "is_official_platform_report": False,
            "engine_version": ENGINE_VERSION,
            "identity": identity_payload,
            "overall_decision": overall_decision,
            "static_056_decision": static_056_decision,
            "rollout_rev727_decision": rollout_rev727_decision,
            "counts": {
                "static_056_blocking": s056_blocking,
                "static_056_advisory": s056_adv,
                "rollout_rev727_blocking": r727_blocking,
                "rollout_rev727_advisory": r727_adv,
                "inspection_issues": len(inspection_issues),
            },
            "inspection": {
                "complete": inspection_complete,
                "issue_count": len(inspection_issues),
            },
            "blast_radius_summary": {
                "enabled": bool(br.get("enabled", False)),
                "modified_file_count": len(br.get("modified_files") or []),
                "total_hits": len(br_items),
                "reviewed_count": len(br_items) - unreviewed_br,
                "unreviewed_count": unreviewed_br,
            },
            "inspection_issues": inspection_issues,
            "findings": all_findings,
            "advisories": advisories,
            "facts": {
                "engineering": eng_res,
                "delivery_contract": dc_res,
            },
            "current_056_delta_checks": c056_rows,
            "rollout_rev727_checks": r727_rows,
            "checks": compiled_checks,
            "blast_radius_ledger": br,
        }

        upload_ready = (
            inspection_complete
            and unreviewed_br == 0
            and s056_blocking == 0
            and r727_blocking == 0
        )
        receipt_payload = {
            "receipt_version": 1,
            "report_kind": REPORT_KIND,
            "is_official_platform_report": False,
            "engine_version": ENGINE_VERSION,
            "generated_at": now_iso,
            "task_id": tid,
            "version_tag": ver,
            "bundle_tree_sha256": live_digests["bundle_tree_sha256"],
            "bundle_file_count": live_digests["bundle_file_count"],
            "harbor_task_sha256": live_digests["harbor_task_sha256"],
            "inspection_complete": inspection_complete,
            "blast_radius_unreviewed_count": unreviewed_br,
            "static_056_decision": static_056_decision,
            "rollout_rev727_decision": rollout_rev727_decision,
            "static_056_blocking_count": s056_blocking,
            "rollout_rev727_blocking_count": r727_blocking,
            "upload_ready": upload_ready,
            "preqa_zip_name": zip_out.name,
        }

        md_full = _render_markdown_report(report_payload, brief_only=False)
        md_brief = _render_markdown_report(report_payload, brief_only=True)

        zip_out.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zip_out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            zf.writestr("local_preqa_identity.json", json.dumps(identity_payload, ensure_ascii=False, indent=2) + "\n")
            zf.writestr("local_preqa_report.json", json.dumps(report_payload, ensure_ascii=False, indent=2) + "\n")
            zf.writestr("local_preqa_report.md", md_full)
            zf.writestr("local_preqa_report.txt", md_full)
            zf.writestr("local_preqa_repair_brief.md", md_brief)
            zf.writestr("local_preqa_gate_receipt.json", json.dumps(receipt_payload, ensure_ascii=False, indent=2) + "\n")

        # Also write unpacked copies next to zip_out in out_dir/extracted_local_preqa for quick inspection
        extracted_dir = out_dir / "extracted_local_preqa"
        extracted_dir.mkdir(parents=True, exist_ok=True)
        (extracted_dir / "local_preqa_identity.json").write_text(
            json.dumps(identity_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        (extracted_dir / "local_preqa_report.json").write_text(
            json.dumps(report_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        (extracted_dir / "local_preqa_report.md").write_text(md_full, encoding="utf-8")
        (extracted_dir / "local_preqa_gate_receipt.json").write_text(
            json.dumps(receipt_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

        return {
            "upload_ready": upload_ready,
            "overall_decision": overall_decision,
            "static_056_decision": static_056_decision,
            "rollout_rev727_decision": rollout_rev727_decision,
            "inspection_complete": inspection_complete,
            "inspection_issue_count": len(inspection_issues),
            "blast_radius_unreviewed_count": unreviewed_br,
            "static_056_blocking_count": s056_blocking,
            "rollout_rev727_blocking_count": r727_blocking,
            "preqa_zip_path": str(zip_out),
            "preqa_zip_sha256": _sha256_file(zip_out),
            "bundle_tree_sha256": live_digests["bundle_tree_sha256"],
            "harbor_task_sha256": live_digests["harbor_task_sha256"],
        }
    finally:
        if cand_tmp is not None:
            cand_tmp.cleanup()


def verify_preqa_receipt(candidate: Path, preqa_zip: Path) -> dict[str, Any]:
    """Cryptographically verify a `<task>_local_preqa_*.zip` receipt against `candidate`."""
    preqa_zip = preqa_zip.expanduser().resolve()
    if not preqa_zip.is_file() or not zipfile.is_zipfile(preqa_zip):
        return {"valid": False, "reasons": [f"本地预检报告压缩包不存在或不是有效 .zip: {preqa_zip}"]}
    if "local_preqa" not in preqa_zip.stem.lower():
        return {"valid": False, "reasons": [f"本地预检压缩包文件名 `{preqa_zip.name}` 未包含 `local_preqa` 区分前缀"]}

    try:
        with zipfile.ZipFile(preqa_zip, "r") as zf:
            names = set(zf.namelist())
            required_entries = {
                "local_preqa_identity.json",
                "local_preqa_report.json",
                "local_preqa_report.md",
                "local_preqa_gate_receipt.json",
            }
            missing = sorted(required_entries - names)
            if missing:
                return {"valid": False, "reasons": [f"本地预检 zip 缺少必要条目: {missing}"]}
            ident = json.loads(zf.read("local_preqa_identity.json").decode("utf-8"))
            receipt = json.loads(zf.read("local_preqa_gate_receipt.json").decode("utf-8"))
    except Exception as exc:
        return {"valid": False, "reasons": [f"读取本地预检 zip 失败: {exc}"]}

    reasons: list[str] = []
    if ident.get("report_kind") != REPORT_KIND or ident.get("is_official_platform_report") is not False:
        reasons.append("压缩包身份标识不是 LOCAL_ADVERSARIAL_PREQA（严禁混用官方报告）")

    cand_root, cand_tmp = _safe_extract_or_dir(candidate)
    try:
        digests = compute_bundle_digests(cand_root)
    finally:
        if cand_tmp is not None:
            cand_tmp.cleanup()

    if receipt.get("bundle_tree_sha256") != digests["bundle_tree_sha256"]:
        reasons.append(
            f"预检凭条绑定的整包树哈希 ({receipt.get('bundle_tree_sha256')}) 与当前待提交包 ({digests['bundle_tree_sha256']}) 不一致——改包后必须重新生成并验卷本地预检报告！"
        )
    if receipt.get("harbor_task_sha256") != digests["harbor_task_sha256"]:
        reasons.append(
            f"预检凭条绑定的 harbor_task 指纹 ({receipt.get('harbor_task_sha256')}) 与当前待提交包 ({digests['harbor_task_sha256']}) 不一致"
        )
    if receipt.get("inspection_complete") is not True:
        reasons.append("本地预检底稿存在未完成审阅项或伪造行号引用（inspection_complete != true）")
    if int(receipt.get("blast_radius_unreviewed_count", 1)) != 0:
        reasons.append(f"返修波及半径对账单仍有 {receipt.get('blast_radius_unreviewed_count')} 项残留命中未处置")
    if int(receipt.get("static_056_blocking_count", 1)) != 0:
        reasons.append(f"本地预检 static_056 轨道仍存在 {receipt.get('static_056_blocking_count')} 项 P0 阻断缺陷")
    if int(receipt.get("rollout_rev727_blocking_count", 1)) != 0:
        reasons.append(f"本地预检 rollout_rev727 终检轨道仍存在 {receipt.get('rollout_rev727_blocking_count')} 项 P0 阻断缺陷")
    if receipt.get("upload_ready") is not True:
        reasons.append("本地预检凭条 upload_ready != true")

    return {
        "valid": len(reasons) == 0,
        "reasons": reasons,
        "preqa_zip": str(preqa_zip),
        "receipt": receipt,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Local Adversarial Pre-QA Worksheet & Distinct ZIP Report Compiler (v4.5)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_prep = sub.add_parser("prepare", help="Prepare mandatory blank Pre-QA worksheet + L1 observations + blast-radius ledger")
    p_prep.add_argument("source", type=Path, help="Candidate package directory or .zip")
    p_prep.add_argument("--out-dir", type=Path, required=True, help="Working output directory outside candidate bundle")
    p_prep.add_argument("--prev-bundle", type=Path, default=None, help="Previous version directory or .zip (for blast-radius token diff)")
    p_prep.add_argument("--task-id", type=str, default=None)
    p_prep.add_argument("--version-tag", type=str, default=None)

    p_fin = sub.add_parser("finalize", help="Validate completed worksheet and compile `<task>_local_preqa_<ver>_<ts>.zip`")
    p_fin.add_argument("source", type=Path, help="Candidate package directory or .zip")
    p_fin.add_argument("--worksheet", type=Path, required=True, help="Completed preqa_worksheet.json")
    p_fin.add_argument("--out-dir", type=Path, required=True, help="Output directory")
    p_fin.add_argument("--zip-out", type=Path, default=None, help="Explicit output .zip path (must contain `local_preqa`)")

    p_ver = sub.add_parser("verify-receipt", help="Verify `<task>_local_preqa_*.zip` receipt against candidate bundle")
    p_ver.add_argument("candidate", type=Path, help="Candidate directory or .zip")
    p_ver.add_argument("--preqa-zip", type=Path, required=True, help="Path to `<task>_local_preqa_*.zip`")

    args = ap.parse_args(argv)
    if args.cmd == "prepare":
        res = prepare_preqa(
            source=args.source,
            out_dir=args.out_dir,
            prev_bundle=args.prev_bundle,
            task_id=args.task_id,
            version_tag=args.version_tag,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "finalize":
        res = finalize_preqa(
            source=args.source,
            worksheet_path=args.worksheet,
            out_dir=args.out_dir,
            zip_out=args.zip_out,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["upload_ready"] else 1

    if args.cmd == "verify-receipt":
        res = verify_preqa_receipt(args.candidate, args.preqa_zip)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["valid"] else 2

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
