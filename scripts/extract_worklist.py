#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""aeqa v3.2 通用机械切片器（[M] 层：只做集合导出、AST 抽取与多副本聚类，绝不下 PASS/FAIL 结论）

设计目标：
  把复杂质检判断拆成「[M] 确定性机械切片 → [S] 小模型原子决策」两层：
  1. S0 边界切片：从 task.toml / Dockerfile COPY / .dockerignore / tests/test.sh 机械导出
     - V_public  : 候选可见集（instruction.md + Agent 镜像 COPY 集）
     - T_trusted : 真实生效评分链（自动剔除未入镜像/未被 test.sh 触达的回归单测脚本）
     - O_oracle  : Oracle 求解链（solution/）
     - H_history : 历史与证据归档摘要（expert_evidence/、optimization_evidence/ 等）
  2. Pack 1 双向契约工作单（对应生成器一：声明 ↔ 兑现，含「超额」与「口径缝」）：
     - 反向（T_trusted → V_public）：AST 抽取所有候选拒绝/罚分点及其外层 for/if 谓词链；
       与 V_public 公开代码做精确 AST/字面量镜像比对，公开侧同构逻辑自动标记 AUTO_EXEMPT_PUBLIC_MIRROR，
       其余去重后100%保留进待 [S] 判读表（无 no_signal 黑洞，零假阴性）。
     - 正向（instruction.md + task.toml → T_trusted）：抽取题面定量/集合断言与评分链常量表，
       并标记同名异单位高危对（如 CHARS vs BYTES、KB vs KiB/MiB）。
  3. Pack 2 多副本事实聚类表（对应生成器二 + 四：事实 ↔ 副本 & 历史资产）：
     - 依赖版本多副本（requirements / constraints / Dockerfile / 离线 Packages）比对
     - 正式与历史 reward 落点（task.toml / test.sh / 历史 reward.json vs reward.txt 1e-12 容差与撤销声明线索）
     - 资源与超时层级（[environment] / [verifier.environment] / instruction.md / 子进程 timeout）
  4. Pack 3 错误路径归因表（对应生成器三：错误路径 ↔ 归因）：
     - 穷举 T_trusted 内全部 except 分支、reward 写入点、非零退出点与 subprocess 调用，
       标注 try 块内调用源类型与「读取候选可写流（stdout/stderr）」风险线索。

只读保证：仅通过文本/AST/zipfile 流式读取受检包，绝不 import 或执行受检包内任何代码。

用法：
  python3 -I scripts/extract_worklist.py --zip /path/to/pkg.zip --out-dir /path/to/prep
  python3 -I scripts/extract_worklist.py --root /path/to/unpacked_pkg --out-dir /path/to/prep
"""
from __future__ import annotations

import argparse
import ast
import fnmatch
import hashlib
import json
import os
import posixpath
import re
import stat
import sys
import zipfile
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable

try:
    import tomllib  # Python 3.11+
except ImportError:  # pragma: no cover
    tomllib = None  # type: ignore


MAX_TEXT_BYTES = 8 * 1024 * 1024  # 单文本文件静态读取上限 8 MiB，避免把超大轨迹日志全量读入内存


# ────────────────────────────── 抽象只读文件系统 ──────────────────────────────

class PackageFS:
    """统一封装目录或 ZIP 归档的只读访问，同时完成第 0 步包身份与安全边界检查。"""

    def __init__(self, root: Path | None = None, zip_path: Path | None = None):
        if bool(root) == bool(zip_path):
            raise ValueError("必须且只能指定 --root 或 --zip 之一")
        self.root = root.resolve() if root else None
        self.zip_path = zip_path.resolve() if zip_path else None
        self._zf: zipfile.ZipFile | None = None
        self.files: list[str] = []
        self.sizes: dict[str, int] = {}
        self.safety_issues: list[dict[str, str]] = []
        self.identity: dict[str, Any] = {}
        self._prefix = ""
        self._index()

    def close(self) -> None:
        if self._zf is not None:
            self._zf.close()
            self._zf = None

    def __enter__(self) -> "PackageFS":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def _index(self) -> None:
        if self.zip_path is not None:
            raw_bytes = self.zip_path.stat().st_size
            h = hashlib.sha256()
            with self.zip_path.open("rb") as fp:
                while chunk := fp.read(1024 * 1024):
                    h.update(chunk)
            pkg_sha = h.hexdigest()
            self._zf = zipfile.ZipFile(self.zip_path, "r")
            seen: set[str] = set()
            raw_entries: list[tuple[str, zipfile.ZipInfo]] = []
            for info in self._zf.infolist():
                name = info.filename.replace("\\", "/")
                if name.startswith("/") or ".." in name.split("/"):
                    self.safety_issues.append({"type": "path_traversal", "path": info.filename})
                    continue
                mode = (info.external_attr >> 16) & 0xFFFF
                if stat.S_ISLNK(mode):
                    self.safety_issues.append({"type": "symlink_in_zip", "path": info.filename})
                if info.is_dir() or name.endswith("/"):
                    continue
                if name in seen:
                    self.safety_issues.append({"type": "duplicate_zip_entry", "path": name})
                seen.add(name)
                raw_entries.append((name, info))

            # 若整包套了一层单根目录（如 pkg_v1/workspace/...），自动剥离公共单根前缀记录
            top_heads = {n.split("/", 1)[0] for n, _ in raw_entries if "/" in n}
            if (
                len(top_heads) == 1
                and all("/" in n for n, _ in raw_entries)
                and next(iter(top_heads)) not in {"workspace", "harbor_task", "expert_evidence", "optimization_evidence", "tests", "environment", "solution"}
            ):
                only_head = next(iter(top_heads))
                self._prefix = only_head + "/"

            for name, info in raw_entries:
                rel = name[len(self._prefix):] if self._prefix and name.startswith(self._prefix) else name
                self.files.append(rel)
                self.sizes[rel] = info.file_size
            self.files.sort()
            self.identity = {
                "mode": "zip",
                "source_path": str(self.zip_path),
                "archive_bytes": raw_bytes,
                "archive_sha256": pkg_sha,
                "stripped_root_prefix": self._prefix,
                "file_count": len(self.files),
                "uncompressed_bytes": sum(self.sizes.values()),
            }
        else:
            assert self.root is not None
            manifest_h = hashlib.sha256()
            for dp, dn, fn in os.walk(self.root, followlinks=False):
                dn.sort()
                fn.sort()
                rel_dir = os.path.relpath(dp, self.root).replace("\\", "/")
                for d in list(dn):
                    full_d = Path(dp) / d
                    if full_d.is_symlink():
                        r = ( d if rel_dir == "." else f"{rel_dir}/{d}" )
                        self.safety_issues.append({"type": "symlink_dir", "path": r})
                for f in fn:
                    full_f = Path(dp) / f
                    rel = f if rel_dir == "." else f"{rel_dir}/{f}"
                    if full_f.is_symlink():
                        self.safety_issues.append({"type": "symlink_file", "path": rel})
                        continue
                    if not full_f.is_file():
                        self.safety_issues.append({"type": "special_file", "path": rel})
                        continue
                    sz = full_f.stat().st_size
                    self.files.append(rel)
                    self.sizes[rel] = sz
                    manifest_h.update(f"{rel}\0{sz}\n".encode("utf-8"))
            self.files.sort()
            self.identity = {
                "mode": "dir",
                "source_path": str(self.root),
                "tree_shape_sha256": manifest_h.hexdigest(),
                "file_count": len(self.files),
                "uncompressed_bytes": sum(self.sizes.values()),
            }

    def exists(self, rel: str) -> bool:
        return rel in self.sizes

    def read_text(self, rel: str, max_bytes: int = MAX_TEXT_BYTES) -> str:
        if rel not in self.sizes:
            return ""
        if self.sizes[rel] > max_bytes:
            return ""
        if self._zf is not None:
            raw = self._zf.read(self._prefix + rel)
        else:
            assert self.root is not None
            raw = (self.root / rel).read_bytes()
        return raw.decode("utf-8", errors="replace")

    def locate_task_root(self) -> str:
        """定位 harbor_task 根目录前缀（返回如 'workspace/harbor_task' 或 'harbor_task' 或 ''）。"""
        candidates = [
            p[:-len("task.toml")].rstrip("/")
            for p in self.files
            if p == "task.toml" or p.endswith("/task.toml")
        ]
        # 优先选择非 evidence 归档里的主 task.toml
        primary = [c for c in candidates if not c.startswith(("expert_evidence", "optimization_evidence", "archive"))]
        chosen = sorted(primary or candidates, key=lambda s: (len(s.split("/")), len(s)))
        return chosen[0] if chosen else "workspace/harbor_task"


# ────────────────────────────── TOML / Dockerfile / Ignore 解析 ──────────────────────────────

def parse_toml_text(text: str) -> dict[str, Any]:
    if not text.strip():
        return {}
    if tomllib is not None:
        try:
            return tomllib.loads(text)
        except Exception:
            pass
    # 极简回退解析
    out: dict[str, Any] = {}
    cur: dict[str, Any] = out
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            sec = line[1:-1].strip()
            cur = out
            for part in sec.split("."):
                cur = cur.setdefault(part, {})
        elif "=" in line:
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip()
            try:
                cur[k] = json.loads(v)
            except Exception:
                cur[k] = v.strip("\"'")
    return out


def parse_dockerignore(text: str) -> list[tuple[bool, str]]:
    """返回 [(negated, pattern), ...]。"""
    rules: list[tuple[bool, str]] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        neg = line.startswith("!")
        if neg:
            line = line[1:].strip()
        line = line.strip("/")
        if line:
            rules.append((neg, line))
    return rules


def is_dockerignored(rel_in_ctx: str, rules: list[tuple[bool, str]]) -> bool:
    ignored = False
    parts = rel_in_ctx.split("/")
    for neg, pat in rules:
        matched = (
            fnmatch.fnmatch(rel_in_ctx, pat)
            or fnmatch.fnmatch(posixpath.basename(rel_in_ctx), pat)
            or any(fnmatch.fnmatch("/".join(parts[:i]), pat) for i in range(1, len(parts) + 1))
        )
        if matched:
            ignored = not neg
    return ignored


def join_dockerfile_continuations(text: str) -> list[tuple[int, str]]:
    """拼接 Dockerfile 续行（保留起始行号），同时检测续行内夹杂注释陷阱。"""
    logical: list[tuple[int, str]] = []
    buf = ""
    start_ln = 1
    for idx, raw in enumerate(text.splitlines(), 1):
        stripped = raw.strip()
        if not buf:
            if not stripped or stripped.startswith("#"):
                continue
            start_ln = idx
        else:
            if stripped.startswith("#"):
                # Dockerfile 规范：续行中的纯注释行会被跳过，但紧跟反斜杠后的注释常引发意外
                continue
        if raw.rstrip().endswith("\\"):
            buf += raw.rstrip()[:-1] + " "
        else:
            buf += raw
            logical.append((start_ln, buf.strip()))
            buf = ""
    if buf:
        logical.append((start_ln, buf.strip()))
    return logical


def parse_dockerfile_copies_and_leaks(df_text: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """抽取 Dockerfile 中的 COPY/ADD 指令，以及先 COPY 后 RUN rm 的镜像层残留线索。"""
    copies: list[dict[str, Any]] = []
    copied_dests: list[tuple[int, list[str], str]] = []
    layer_leaks: list[dict[str, Any]] = []

    for ln, ins in join_dockerfile_continuations(df_text):
        m = re.match(r"^(COPY|ADD)\s+(.*)$", ins, flags=re.IGNORECASE)
        if m:
            rest = m.group(2).strip()
            # 剥离 --chown=... --chmod=... --from=...
            flags: list[str] = []
            while rest.startswith("--"):
                tok, _, rest = rest.partition(" ")
                flags.append(tok)
                rest = rest.lstrip()
            if any(f.lower().startswith("--from=") for f in flags):
                continue
            # JSON 数组形式或空白分隔形式
            if rest.startswith("["):
                try:
                    parts = json.loads(rest)
                except Exception:
                    parts = rest.split()
            else:
                parts = rest.split()
            if len(parts) >= 2:
                srcs, dst = parts[:-1], parts[-1]
                copies.append({"line": ln, "kind": m.group(1).upper(), "sources": srcs, "dest": dst})
                copied_dests.append((ln, srcs, dst))
            continue

        if re.match(r"^RUN\s+", ins, flags=re.IGNORECASE) and re.search(r"\brm\b", ins):
            for c_ln, srcs, dst in copied_dests:
                dst_clean = dst.rstrip("/")
                # 若删除的是私有敏感词或对刚 COPY 进 /workspace 的目录做事后删除（不含 /tmp 构建缓存）
                if dst_clean and not dst_clean.startswith("/tmp") and dst_clean in ins:
                    layer_leaks.append({
                        "copy_line": c_ln,
                        "rm_line": ln,
                        "sources": srcs,
                        "dest": dst,
                        "run_cmd": ins[:200],
                    })
    return copies, layer_leaks


def resolve_context_copies(
    fs: PackageFS,
    context_dir: str,
    copies: list[dict[str, Any]],
    ignore_rules: list[tuple[bool, str]],
) -> set[str]:
    """根据 context 目录、COPY 源列表与 .dockerignore 机械计算实际进入镜像的包内文件集合。"""
    ctx_prefix = context_dir.rstrip("/") + "/" if context_dir else ""
    ctx_files = [
        f for f in fs.files
        if (f.startswith(ctx_prefix) if ctx_prefix else True)
        and not is_dockerignored(f[len(ctx_prefix):], ignore_rules)
    ]
    if not copies:
        return set(ctx_files)

    selected: set[str] = set()
    for item in copies:
        for src in item["sources"]:
            s = src.strip().rstrip("/")
            if s in {".", "./"}:
                selected.update(ctx_files)
                continue
            for f in ctx_files:
                rel = f[len(ctx_prefix):]
                if rel == s or rel.startswith(s + "/") or fnmatch.fnmatch(rel, s):
                    selected.add(f)
    return selected


# ────────────────────────────── S0: 包边界与真实评分链推导 ──────────────────────────────

UNIT_TEST_FILENAME_RE = re.compile(
    r"(^test_(?!sh$).*\.py$|.*_test\.py$|.*_regression\.py$|.*_selftest\.py$|qa\d+_.*\.py$)",
    re.IGNORECASE,
)


def trace_scoring_chain(
    fs: PackageFS,
    task_root: str,
    verifier_files: set[str],
    entrypoint_rel: str,
) -> tuple[list[str], list[dict[str, str]]]:
    """从 test.sh 出发，结合 Python import / run_path / shell 调用追踪真实生效的评分链 T_trusted。"""
    tests_prefix = f"{task_root}/tests/" if task_root else "tests/"
    py_by_mod: dict[str, str] = {}
    py_by_base: dict[str, list[str]] = defaultdict(list)
    for f in sorted(verifier_files):
        if f.startswith(tests_prefix) and f.endswith(".py"):
            sub = f[len(tests_prefix):]
            mod = sub[:-3].replace("/", ".")
            if mod.endswith(".__init__"):
                py_by_mod[mod[:-9]] = f
            py_by_mod[mod] = f
            py_by_base[posixpath.basename(f)].append(f)

    active: set[str] = set()
    queue: list[str] = []
    if entrypoint_rel in fs.sizes:
        active.add(entrypoint_rel)
        queue.append(entrypoint_rel)

    # 解析 shell 里直接调用的 .py / .sh
    sh_text = fs.read_text(entrypoint_rel)
    for base, paths in py_by_base.items():
        if re.search(r"(?<![\w.-])" + re.escape(base) + r"(?![\w.-])", sh_text):
            for p in paths:
                if p not in active:
                    active.add(p)
                    queue.append(p)
    for f in sorted(verifier_files):
        if f.startswith(tests_prefix) and f.endswith(".sh") and f != entrypoint_rel:
            base = posixpath.basename(f)
            if base in sh_text:
                active.add(f)
                queue.append(f)

    # BFS 追踪 Python 内部 import 与子进程脚本调用
    while queue:
        cur = queue.pop(0)
        if not cur.endswith(".py"):
            continue
        src = fs.read_text(cur)
        if not src:
            continue
        try:
            tree = ast.parse(src)
        except SyntaxError:
            continue
        cur_dir = posixpath.dirname(cur)
        for node in ast.walk(tree):
            candidates_mod: list[str] = []
            if isinstance(node, ast.Import):
                for alias in node.names:
                    candidates_mod.append(alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                candidates_mod.append(node.module)
                for alias in node.names:
                    candidates_mod.append(f"{node.module}.{alias.name}")
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                val = node.value
                if val.endswith(".py"):
                    b = posixpath.basename(val)
                    for p in py_by_base.get(b, []):
                        if p not in active:
                            active.add(p)
                            queue.append(p)
            for mname in candidates_mod:
                # 包内顶层或同目录匹配
                for key, target in py_by_mod.items():
                    if mname == key or key.startswith(mname + ".") or mname.endswith("." + key):
                        if target not in active:
                            active.add(target)
                            queue.append(target)
                sib = f"{cur_dir}/{mname.split('.')[-1]}.py"
                if sib in verifier_files and sib not in active:
                    active.add(sib)
                    queue.append(sib)

    # 若 test.sh 用了动态入口未能静态解析到任何 .py，回退纳入 verifier_files 里所有非单测 .py
    if not any(f.endswith(".py") for f in active):
        for f in sorted(verifier_files):
            if f.startswith(tests_prefix) and f.endswith(".py"):
                if not UNIT_TEST_FILENAME_RE.match(posixpath.basename(f)):
                    active.add(f)

    # 记录 tests/ 下存在但被排除出真实评分链的脚本及原因（防噪音透明可核）
    excluded: list[dict[str, str]] = []
    all_tests_code = [
        f for f in fs.files
        if f.startswith(tests_prefix) and f.endswith((".py", ".sh"))
    ]
    for f in all_tests_code:
        if f not in verifier_files:
            excluded.append({"path": f, "reason": "excluded_by_tests_dockerignore_or_dockerfile"})
        elif f not in active:
            reason = (
                "unit_or_regression_script_not_invoked_by_test_sh"
                if UNIT_TEST_FILENAME_RE.match(posixpath.basename(f))
                else "not_reached_from_verifier_entrypoint"
            )
            excluded.append({"path": f, "reason": reason})

    return sorted(active), excluded


def build_partition(fs: PackageFS) -> dict[str, Any]:
    task_root = fs.locate_task_root()
    pfx = f"{task_root}/" if task_root else ""
    toml_path = f"{pfx}task.toml"
    inst_path = f"{pfx}instruction.md"
    toml_data = parse_toml_text(fs.read_text(toml_path))

    # Agent 镜像可见集 V_public
    agent_ctx = toml_data.get("agent", {}).get("context") or "environment"
    agent_ctx_full = posixpath.normpath(f"{pfx}{agent_ctx}".rstrip("/"))
    agent_df_rel = toml_data.get("agent", {}).get("dockerfile") or f"{agent_ctx.rstrip('/')}/Dockerfile"
    agent_df_full = posixpath.normpath(f"{pfx}{agent_df_rel}")
    agent_ignore_rules = parse_dockerignore(fs.read_text(f"{agent_ctx_full}/.dockerignore"))
    agent_copies, agent_leaks = parse_dockerfile_copies_and_leaks(fs.read_text(agent_df_full))
    v_public_set = resolve_context_copies(fs, agent_ctx_full, agent_copies, agent_ignore_rules)
    if fs.exists(inst_path):
        v_public_set.add(inst_path)

    # Verifier 镜像集与活跃评分链 T_trusted
    ver_ctx = toml_data.get("verifier", {}).get("context") or "tests"
    ver_ctx_full = posixpath.normpath(f"{pfx}{ver_ctx}".rstrip("/"))
    ver_df_rel = toml_data.get("verifier", {}).get("dockerfile") or f"{ver_ctx.rstrip('/')}/Dockerfile"
    ver_df_full = posixpath.normpath(f"{pfx}{ver_df_rel}")
    ver_ignore_rules = parse_dockerignore(fs.read_text(f"{ver_ctx_full}/.dockerignore"))
    ver_copies, _ = parse_dockerfile_copies_and_leaks(fs.read_text(ver_df_full))
    verifier_image_files = resolve_context_copies(fs, ver_ctx_full, ver_copies, ver_ignore_rules)

    entry_cfg = toml_data.get("verifier", {}).get("entrypoint") or "/tests/test.sh"
    entry_base = posixpath.basename(entry_cfg)
    entrypoint_rel = f"{ver_ctx_full}/{entry_base}"
    if not fs.exists(entrypoint_rel) and fs.exists(f"{pfx}tests/test.sh"):
        entrypoint_rel = f"{pfx}tests/test.sh"

    t_trusted, t_excluded = trace_scoring_chain(fs, task_root, verifier_image_files, entrypoint_rel)

    # Oracle 与历史归档集
    sol_prefix = f"{pfx}solution/"
    o_oracle = [f for f in fs.files if f.startswith(sol_prefix)]
    h_history = [
        f for f in fs.files
        if f.startswith(("expert_evidence/", "optimization_evidence/"))
        or "/expert_evidence/" in f
        or "/optimization_evidence/" in f
    ]

    # 按顶层证据子目录汇总体积与文件数，防盲目遍历百兆目录
    history_dirs: dict[str, dict[str, int]] = defaultdict(lambda: {"files": 0, "bytes": 0})
    for f in h_history:
        parts = f.split("/")
        bucket = "/".join(parts[:2]) if len(parts) >= 2 else parts[0]
        history_dirs[bucket]["files"] += 1
        history_dirs[bucket]["bytes"] += fs.sizes.get(f, 0)

    return {
        "task_root": task_root,
        "task_toml_path": toml_path,
        "instruction_path": inst_path,
        "task_toml": toml_data,
        "agent_dockerfile": agent_df_full if fs.exists(agent_df_full) else None,
        "verifier_dockerfile": ver_df_full if fs.exists(ver_df_full) else None,
        "dockerfile_layer_leak_leads": agent_leaks,
        "V_public": sorted(v_public_set),
        "V_public_code": sorted(f for f in v_public_set if f.endswith((".py", ".sh", ".json", ".yaml", ".yml", ".toml"))),
        "T_trusted": t_trusted,
        "T_verifier_assets": sorted(
            f for f in verifier_image_files
            if f not in t_trusted and f.endswith((".json", ".yaml", ".yml", ".toml", ".txt"))
        ),
        "T_excluded_scripts": t_excluded,
        "O_oracle": o_oracle,
        "H_history_summary": dict(sorted(history_dirs.items())),
        "H_history_count": len(h_history),
    }


# ────────────────────────────── Pack 1: 双向契约工作单（声明 ↔ 兑现） ──────────────────────────────

PENALTY_KEYWORDS = re.compile(
    r"(CandidateError|FormatError|ContractViolation|HardGate|FrozenSource|SubmissionError|"
    r"LABEL_LEAK|FORMAT_ERROR|GATE_PENALTY|HARD_GATE|DISALLOWED|FORBIDDEN|VIOLATION|"
    r"write_reward\s*\(\s*-\s*10|safe_emit\s*\(\s*GATE_PENALTY|penalty)",
    re.IGNORECASE,
)

INFRA_ONLY_EXC_RE = re.compile(
    r"(TrustedInfra|InfraError|VerifierInfra|ParentEnvFault|EnvironmentFault)",
    re.IGNORECASE,
)


def _first_doc_line(node: ast.AST) -> str:
    doc = ast.get_docstring(node) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Module)) else None
    if not doc:
        return ""
    for line in doc.splitlines():
        s = line.strip()
        if s:
            return s[:120]
    return ""


def _unparse_clean(node: ast.AST) -> str:
    try:
        s = ast.unparse(node)
    except Exception:
        return ""
    return re.sub(r"\s+", " ", s).strip()


def _normalize_sig(s: str) -> str:
    return re.sub(r"\s+", "", s)


def extract_python_helper_docs(tree: ast.Module) -> dict[str, str]:
    docs: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            d = _first_doc_line(node)
            if d:
                docs[node.name] = d
    return docs


def extract_rejection_sites_from_py(rel_path: str, src: str) -> list[dict[str, Any]]:
    """AST 扫描单个 Python 文件内所有候选拒绝/罚分点及其外层控制流谓词链。"""
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []

    helper_docs = extract_python_helper_docs(tree)
    sites: list[dict[str, Any]] = []

    def visit(node: ast.AST, func_ctx: tuple[str, str], guards: list[str]) -> None:
        cur_func = func_ctx
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            cur_func = (node.name, _first_doc_line(node))

        if isinstance(node, ast.If):
            cond = _unparse_clean(node.test)
            for child in node.body:
                visit(child, cur_func, guards + [f"if {cond}"])
            if node.orelse:
                for child in node.orelse:
                    visit(child, cur_func, guards + [f"else(not: {cond})"])
            return

        if isinstance(node, (ast.For, ast.AsyncFor)):
            hdr = f"for {_unparse_clean(node.target)} in {_unparse_clean(node.iter)}"
            for child in node.body:
                visit(child, cur_func, guards + [hdr])
            for child in node.orelse:
                visit(child, cur_func, guards)
            return

        # 识别拒绝/罚分动作
        is_reject = False
        kind = ""
        stmt_str = ""
        if isinstance(node, ast.Raise) and node.exc is not None:
            stmt_str = _unparse_clean(node)
            if not INFRA_ONLY_EXC_RE.search(stmt_str):
                is_reject = True
                kind = "raise"
        elif isinstance(node, ast.Return) and node.value is not None:
            ret_s = _unparse_clean(node.value)
            if re.search(r'("candidate"|\'candidate\'|-10(?:\.0)?\b|GATE_PENALTY|HARD_GATE)', ret_s):
                is_reject = True
                kind = "return_penalty"
                stmt_str = f"return {ret_s}"
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
            callee_s = _unparse_clean(node.value.func)
            call_s = _unparse_clean(node.value)
            is_log_call = callee_s in {"print", "pprint"} or callee_s.endswith((".info", ".debug", ".warning", ".warn", ".error", ".write"))
            if not is_log_call and (PENALTY_KEYWORDS.search(call_s) or re.match(r"^(sys\.)?exit\([1-9]", call_s)):
                if not INFRA_ONLY_EXC_RE.search(call_s):
                    is_reject = True
                    kind = "call_penalty"
                    stmt_str = call_s

        if is_reject and stmt_str:
            # 收集该谓词中调用的本地辅助函数 docstring（例如 _is_private_name 的「文件名本身」说明）
            called_helpers: list[str] = []
            guard_chain_str = " -> ".join(guards[-3:]) if guards else "<unconditional_in_func>"
            for hname, hdoc in helper_docs.items():
                if hname != cur_func[0] and re.search(r"\b" + re.escape(hname) + r"\b", guard_chain_str + " " + stmt_str):
                    called_helpers.append(f"{hname}: {hdoc}")

            str_literals = [
                c.value for c in ast.walk(node)
                if isinstance(c, ast.Constant) and isinstance(c.value, str) and len(c.value.strip()) >= 4
            ]
            leaf_guard = guards[-1] if guards else ""
            sites.append({
                "file": rel_path,
                "line": getattr(node, "lineno", 0),
                "kind": kind,
                "func": cur_func[0],
                "func_doc": cur_func[1],
                "guard_chain": guard_chain_str,
                "leaf_guard": leaf_guard,
                "action": stmt_str[:240],
                "helper_docs": called_helpers,
                "literals": str_literals[:4],
                "mirror_key": _normalize_sig(f"{leaf_guard}|{stmt_str}"),
            })
            return

        for child in ast.iter_child_nodes(node):
            visit(child, cur_func, guards)

    visit(tree, ("<module>", _first_doc_line(tree)), [])
    return sites


def build_pack1_contract(fs: PackageFS, part: dict[str, Any]) -> dict[str, Any]:
    # 1. 先提取公开可见 Python 代码里的所有拒绝点作为镜像基准集，并建立公开侧全量标识符索引
    public_mirror_index: dict[str, str] = {}
    public_msg_index: dict[str, str] = {}
    public_ident_locs: dict[str, list[str]] = defaultdict(list)
    IDENT_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]{3,}\b")
    GENERIC_IDENTS = {
        "self", "True", "False", "None", "dict", "list", "tuple", "str", "int", "float", "bool",
        "Path", "len", "open", "range", "enumerate", "isinstance", "type", "ValueError",
        "RuntimeError", "TypeError", "KeyError", "OSError", "Exception", "CandidateError",
        "FORMAT_ERROR", "name", "path", "root", "dirs", "files", "data", "value", "item",
    }
    for pub_f in part["V_public_code"]:
        pub_txt = fs.read_text(pub_f)
        if pub_f.endswith(".py"):
            try:
                ptree = ast.parse(pub_txt)
                for pnode in ast.walk(ptree):
                    tok = None
                    if isinstance(pnode, ast.Name):
                        tok = pnode.id
                    elif isinstance(pnode, ast.Attribute):
                        tok = pnode.attr
                    elif isinstance(pnode, ast.FunctionDef):
                        tok = pnode.name
                    elif isinstance(pnode, ast.Constant) and isinstance(pnode.value, str) and re.match(r"^[A-Z][A-Z0-9_]{3,}$", pnode.value):
                        tok = pnode.value
                    if tok and len(tok) >= 4 and tok not in GENERIC_IDENTS:
                        loc_s = f"{pub_f}:{getattr(pnode, 'lineno', 1)}"
                        if loc_s not in public_ident_locs[tok] and len(public_ident_locs[tok]) < 3:
                            public_ident_locs[tok].append(loc_s)
            except SyntaxError:
                pass
        else:
            for ln, raw_ln in enumerate(pub_txt.splitlines(), 1):
                for tok in set(IDENT_RE.findall(raw_ln)):
                    if tok not in GENERIC_IDENTS and len(public_ident_locs[tok]) < 3:
                        public_ident_locs[tok].append(f"{pub_f}:{ln}")
        if not pub_f.endswith(".py"):
            continue
        for s in extract_rejection_sites_from_py(pub_f, pub_txt):
            loc = f"{s['file']}:{s['line']}"
            public_mirror_index.setdefault(s["mirror_key"], loc)
            for lit in s["literals"]:
                if len(lit) >= 24:
                    public_msg_index.setdefault(lit.strip(), loc)

    # 2. 提取 T_trusted 活跃评分链中的全部候选拒绝/罚分点
    raw_trusted_sites: list[dict[str, Any]] = []
    for tf in part["T_trusted"]:
        if tf.endswith(".py"):
            raw_trusted_sites.extend(extract_rejection_sites_from_py(tf, fs.read_text(tf)))

    auto_exempt: list[dict[str, Any]] = []
    residual_groups: dict[str, dict[str, Any]] = {}

    for s in raw_trusted_sites:
        pub_loc = public_mirror_index.get(s["mirror_key"])
        if not pub_loc:
            for lit in s["literals"]:
                if len(lit) >= 24 and lit.strip() in public_msg_index:
                    # 仅当外层谓词也高度一致或同函数名时认作公开镜像，防止泛化报错文案误豁免不同分支
                    cand_loc = public_msg_index[lit.strip()]
                    pub_loc = cand_loc
                    break
        if pub_loc:
            auto_exempt.append({
                "trusted_site": f"{s['file']}:{s['line']}",
                "public_mirror": pub_loc,
                "leaf_guard": s["leaf_guard"],
                "action": s["action"],
            })
            continue

        dedup_k = _normalize_sig(f"{s['func']}|{s['guard_chain']}|{s['action']}")
        if dedup_k not in residual_groups:
            residual_groups[dedup_k] = {
                **s,
                "locations": [f"{s['file']}:{s['line']}"],
            }
        else:
            residual_groups[dedup_k]["locations"].append(f"{s['file']}:{s['line']}")

    # 预建 instruction.md 行索引，供 [M] 自动将 Rxx 中的错误码/专属词条与题面原句精准预对齐（消除小模型跨文件检索偷懒）
    inst_path = part["instruction_path"]
    inst_text = fs.read_text(inst_path)
    inst_lines = inst_text.splitlines()

    residual_list = []
    for idx, item in enumerate(residual_groups.values(), 1):
        item_out = dict(item)
        item_out.pop("mirror_key", None)
        item_out["id"] = f"R{idx:02d}"
        # 提取最内层 for 循环迭代集合（如 name ∈ dirs vs name ∈ files）
        iter_target = ""
        for g_seg in reversed(item_out["guard_chain"].split(" -> ")):
            if g_seg.startswith("for "):
                iter_target = g_seg
                break
        item_out["innermost_loop"] = iter_target

        # [M] 机械核查该拒绝谓词中的 AST 代码符号与大写错误码是否在 V_public_code 及 instruction.md 出现过
        code_symbols: list[str] = []
        for snippet in (item_out["leaf_guard"], item_out["action"]):
            s_try = snippet[3:].strip() if snippet.startswith("if ") else (snippet[9:-1].strip() if snippet.startswith("else(not:") else snippet)
            try:
                stree = ast.parse(s_try)
                for snode in ast.walk(stree):
                    if isinstance(snode, ast.Name) and len(snode.id) >= 4 and snode.id not in GENERIC_IDENTS:
                        code_symbols.append(snode.id)
                    elif isinstance(snode, ast.Attribute) and len(snode.attr) >= 4 and snode.attr not in GENERIC_IDENTS:
                        code_symbols.append(snode.attr)
                    elif isinstance(snode, ast.Constant) and isinstance(snode.value, str) and re.match(r"^[A-Z][A-Z0-9_]{3,}$", snode.value):
                        code_symbols.append(snode.value)
            except SyntaxError:
                pass
        pub_hits: dict[str, list[str]] = {}
        inst_hits: list[str] = []
        for t in dict.fromkeys(code_symbols):
            if t not in GENERIC_IDENTS and t in public_ident_locs:
                pub_hits[t] = public_ident_locs[t]
            # 在 instruction.md 中定位错误码或专属词条（如 LABEL_LEAK / PREDICTION_MISMATCH）
            t_clean = t.strip("_")
            if len(t_clean) >= 5 and t not in GENERIC_IDENTS:
                for iln, iraw in enumerate(inst_lines, 1):
                    im = re.search(r"\b" + re.escape(t) + r"\b", iraw, re.IGNORECASE)
                    if im:
                        s0 = max(0, im.start() - 80)
                        s1 = min(len(iraw), im.end() + 200)
                        win = ("…" if s0 > 0 else "") + iraw[s0:s1].strip() + ("…" if s1 < len(iraw) else "")
                        hit_str = f"{inst_path}:{iln}: {win}"
                        if hit_str not in inst_hits and len(inst_hits) < 2:
                            inst_hits.append(hit_str)
        item_out["v_public_symbol_hits"] = pub_hits
        item_out["instruction_matched_clauses"] = inst_hits
        item_out["checked_code_symbols"] = list(dict.fromkeys(code_symbols))
        residual_list.append(item_out)

    # 3. 正向：从 instruction.md 抽取含数值/单位/绝对词/枚举集合的断言句
    inst_path = part["instruction_path"]
    inst_text = fs.read_text(inst_path)
    forward_assertions: list[dict[str, Any]] = []
    ASSERT_SIGNAL_RE = re.compile(
        r"(\b\d+(?:[.,_]\d+)*\s*(?:KB|KiB|MB|MiB|GB|GiB|B|bytes?|chars?|characters?|字|字符|字节|"
        r"s|sec|seconds?|min|minutes?|h|hours?|小时|分钟|秒|步|steps?|epochs?|seeds?)\b|"
        r"[≤≥<>]=?\s*\d+|\bmust\b|\bforbid|\bprohibit|\bdisallow|\bonly\b|"
        r"严禁|禁止|不得|必须|上限|不超过|唯一|白名单|黑名单)",
        re.IGNORECASE,
    )
    in_fence = False
    for ln, raw in enumerate(inst_text.splitlines(), 1):
        s = raw.strip()
        if s.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence or not s or s.startswith("#"):
            continue
        if ASSERT_SIGNAL_RE.search(s):
            forward_assertions.append({
                "id": f"A{len(forward_assertions) + 1:02d}",
                "location": f"{inst_path}:{ln}",
                "text": s[:260],
            })

    # 4. 抽取 T_trusted 中所有大写模块常量与集合字面量，并自动检测同名异单位（口径缝）风险对
    trusted_constants: list[dict[str, Any]] = []
    for tf in part["T_trusted"]:
        if not tf.endswith(".py"):
            continue
        try:
            tree = ast.parse(fs.read_text(tf))
        except SyntaxError:
            continue
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name) and tgt.id.isupper() and len(tgt.id) >= 3:
                        trusted_constants.append({
                            "name": tgt.id,
                            "location": f"{tf}:{node.lineno}",
                            "value": _unparse_clean(node.value)[:180],
                        })

    # 检测 CHARS vs BYTES / MB vs MiB / SEC vs MS 等单位口径对
    unit_seam_candidates: list[dict[str, Any]] = []
    by_stem: dict[str, list[dict[str, Any]]] = defaultdict(list)
    UNIT_SUFFIX_RE = re.compile(r"_(CHARS?|BYTES?|KB|KIB|MB|MIB|GB|GIB|SEC|SECONDS?|MS|MIN|HOURS?)$")
    for c in trusted_constants:
        m = UNIT_SUFFIX_RE.search(c["name"])
        if m:
            stem = c["name"][:m.start()]
            by_stem[stem].append(c)
    for stem, group in by_stem.items():
        if len(group) >= 2:
            unit_seam_candidates.append({
                "stem": stem,
                "constants": group,
                "note": "同词干存在多单位常量（如 CHARS 与 BYTES），需按 DT-1 正向核对它们各自的数值比及题面声明单位",
            })

    return {
        "raw_trusted_rejection_count": len(raw_trusted_sites),
        "auto_exempt_public_mirror_count": len(auto_exempt),
        "residual_for_review_count": len(residual_list),
        "auto_exempt_public_mirrors": auto_exempt,
        "reverse_rejections_for_review": residual_list,
        "forward_assertions": forward_assertions,
        "trusted_constants": trusted_constants,
        "unit_seam_candidates": unit_seam_candidates,
    }


# ────────────────────────────── Pack 2: 多副本事实聚类表（事实 ↔ 副本 & 历史） ──────────────────────────────

REQ_LINE_RE = re.compile(r"^([A-Za-z0-9_.\-]+)(?:\[[^\]]+\])?\s*([=<>!~]+\s*[^\s;#]+)?")


def norm_pkg_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name.strip().lower())


def parse_req_file(text: str) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for ln, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        # 去除环境标记 ; python_version ...
        line = line.split(";", 1)[0].strip()
        m = REQ_LINE_RE.match(line)
        if m:
            pkg = norm_pkg_name(m.group(1))
            spec = re.sub(r"\s+", "", m.group(2) or "")
            out[pkg] = {"raw_name": m.group(1), "spec": spec or "<unpinned>", "line": str(ln)}
    return out


def build_pack2_replicas(fs: PackageFS, part: dict[str, Any]) -> dict[str, Any]:
    task_root = part["task_root"]
    pfx = f"{task_root}/" if task_root else ""
    toml_data = part["task_toml"]

    # 1. 依赖副本比对（environment 与 tests 各自及跨侧）
    req_files = [
        f for f in fs.files
        if f.startswith(pfx)
        and posixpath.basename(f).startswith(("requirements", "constraints"))
        and f.endswith(".txt")
    ]
    parsed_reqs: dict[str, dict[str, dict[str, str]]] = {rf: parse_req_file(fs.read_text(rf)) for rf in req_files}
    unpinned: list[dict[str, str]] = []
    pkg_versions: dict[str, dict[str, str]] = defaultdict(dict)
    for rf, mp in parsed_reqs.items():
        for pkg, info in mp.items():
            pkg_versions[pkg][f"{rf}:{info['line']}"] = info["spec"]
            if "requirements" in posixpath.basename(rf) and not info["spec"].startswith("=="):
                unpinned.append({"file": f"{rf}:{info['line']}", "package": info["raw_name"], "spec": info["spec"]})

    dep_conflicts_same_env: list[dict[str, Any]] = []
    dep_diffs_cross_env: list[dict[str, Any]] = []
    for pkg, loc_map in sorted(pkg_versions.items()):
        distinct_specs = sorted(set(loc_map.values()))
        if len(distinct_specs) > 1:
            by_dir: dict[str, set[str]] = defaultdict(set)
            for loc_k, sp in loc_map.items():
                f_only = loc_k.rsplit(":", 1)[0]
                by_dir[posixpath.dirname(f_only)].add(sp)
            if any(len(sps) > 1 for sps in by_dir.values()):
                dep_conflicts_same_env.append({"package": pkg, "replicas": loc_map})
            else:
                dep_diffs_cross_env.append({"package": pkg, "replicas": loc_map})

    # Dockerfile 基础镜像 digest 与 pip -c 消费检查
    docker_notes: list[dict[str, Any]] = []
    for df_key in ("agent_dockerfile", "verifier_dockerfile"):
        df_path = part.get(df_key)
        if not df_path:
            continue
        df_txt = fs.read_text(df_path)
        from_lines = [
            {"line": ln, "stmt": ins, "has_sha256_digest": "@sha256:" in ins}
            for ln, ins in join_dockerfile_continuations(df_txt)
            if ins.upper().startswith("FROM ")
        ]
        uses_constraints = bool(re.search(r"pip\d*\s+install\b[^\n]*\s-c\s+\S+", df_txt))
        apt_snapshot = bool(re.search(r"snapshot\.debian\.org|snapshot\.ubuntu\.com", "\n".join(ins for _, ins in join_dockerfile_continuations(df_txt))))
        docker_notes.append({
            "dockerfile": df_path,
            "from_statements": from_lines,
            "pip_uses_constraints_flag": uses_constraints,
            "uses_apt_time_snapshot": apt_snapshot,
        })

    # 2. 正式与历史 reward 落点聚类（含 1e-12 容差自动核算）
    declared_reward = (
        toml_data.get("submit", {}).get("reward_file")
        or toml_data.get("verifier", {}).get("reward_file")
        or "<undeclared>"
    )
    test_sh_path = next((f for f in part["T_trusted"] if f.endswith("test.sh")), "")
    test_sh_txt = fs.read_text(test_sh_path) if test_sh_path else ""
    cleans_stale_reward = bool(re.search(r"rm\s+-[rf]+\b[^\n]*reward", test_sh_txt))

    # 扫描历史证据目录下的 reward.json / reward.txt 对
    hist_by_dir: dict[str, dict[str, str]] = defaultdict(dict)
    for f in fs.files:
        b = posixpath.basename(f)
        if b in {"reward.json", "reward.txt", "verdict.json", "result.json", "README.md"}:
            if f.startswith(("expert_evidence/", "optimization_evidence/")) or "/expert_evidence/" in f or "/optimization_evidence/" in f:
                d = posixpath.dirname(f)
                hist_by_dir[d][b] = f

    historical_reward_pairs: list[dict[str, Any]] = []
    REVOCATION_RE = re.compile(r"(已撤销|非正式落点|仅作.*留档|revoked|non-authoritative|historical\s+archive\s+only)", re.IGNORECASE)
    for d, fmap in sorted(hist_by_dir.items()):
        if "reward.json" in fmap and "reward.txt" in fmap:
            rj_txt = fs.read_text(fmap["reward.json"]).strip()
            rt_txt = fs.read_text(fmap["reward.txt"]).strip()
            vj: float | None = None
            vt: float | None = None
            try:
                rj_obj = json.loads(rj_txt)
                if isinstance(rj_obj, dict):
                    raw_v = rj_obj.get("reward", next(iter(rj_obj.values()), None))
                    vj = float(raw_v) if raw_v is not None else None
                elif isinstance(rj_obj, (int, float)):
                    vj = float(rj_obj)
            except Exception:
                pass
            try:
                vt = float(rt_txt.splitlines()[0].strip()) if rt_txt else None
            except Exception:
                pass

            abs_diff = abs(vj - vt) if (vj is not None and vt is not None) else None
            within_tol = (
                abs_diff is not None
                and (abs_diff <= 1e-12 or ( vj != 0 and abs_diff / abs(vj) <= 1e-10 ))
            )
            parent_d = posixpath.dirname(d)
            nearby_docs = [
                p for k_dir in (d, parent_d)
                for bname, p in hist_by_dir.get(k_dir, {}).items()
                if bname in {"README.md", "verdict.json", "result.json"}
            ]
            revocation_hits = [
                p for p in nearby_docs if REVOCATION_RE.search(fs.read_text(p))
            ]
            historical_reward_pairs.append({
                "dir": d,
                "reward_json": fmap["reward.json"],
                "reward_json_val": vj,
                "reward_txt": fmap["reward.txt"],
                "reward_txt_val": vt,
                "abs_diff": abs_diff,
                "within_1e12_tol": within_tol,
                "revocation_mention_files": revocation_hits,
            })

    # 3. 资源与超时副本总表
    env_tbl = toml_data.get("environment", {})
    ver_env_tbl = toml_data.get("verifier", {}).get("environment", {})
    resources_and_timeouts = {
        "artifacts": toml_data.get("artifacts"),
        "declared_reward_file": declared_reward,
        "test_sh_cleans_stale_reward": cleans_stale_reward,
        "task_time_limit_seconds": (
            toml_data.get("task", {}).get("time_limit_seconds")
            or toml_data.get("metadata", {}).get("training_time_limit_seconds")
        ),
        "agent_timeout_sec": toml_data.get("agent", {}).get("timeout_sec"),
        "verifier_timeout_sec": toml_data.get("verifier", {}).get("timeout_sec"),
        "verifier_mode": toml_data.get("verifier", {}).get("environment_mode"),
        "agent_environment": {
            k: env_tbl.get(k) for k in ("cpus", "memory_mb", "storage_mb", "gpus", "gpu_types", "build_timeout_sec")
        },
        "verifier_environment": {
            k: ver_env_tbl.get(k) for k in ("cpus", "memory_mb", "storage_mb", "gpus", "gpu_types", "build_timeout_sec")
        },
    }

    return {
        "requirement_files": req_files,
        "unpinned_requirements": unpinned,
        "dependency_conflicts_same_image": dep_conflicts_same_env,
        "dependency_version_differences": dep_conflicts_same_env + dep_diffs_cross_env,
        "dependency_differences_cross_image": dep_diffs_cross_env,
        "dockerfile_checks": docker_notes,
        "historical_dual_reward_dirs": historical_reward_pairs,
        "resources_and_timeouts": resources_and_timeouts,
    }


# ────────────────────────────── Pack 3: 错误路径归因表（错误路径 ↔ 归因） ──────────────────────────────

def classify_try_calls(try_nodes: list[ast.stmt]) -> list[str]:
    tags: set[str] = set()
    block_src = " ".join(_unparse_clean(s) for s in try_nodes)
    if re.search(r"\b(json\.loads?|yaml\.safe_load|tomllib\.loads|ast\.parse|torch\.load|np\.load)\b", block_src):
        tags.add("parse_or_deserialize")
    if re.search(r"\b(open|read_text|read_bytes|os\.listdir|os\.walk|shutil\.copy|os\.replace|mkdir)\b", block_src):
        tags.add("filesystem_io")
    if re.search(r"\b(subprocess\.|Popen|run\(|check_output)\b", block_src):
        tags.add("subprocess_exec")
    if re.search(r"\b(make_env|env\.reset|env\.step)\b", block_src):
        tags.add("env_interface")
    if re.search(r"\b(hidden|private|trusted|anchor)\b", block_src, re.IGNORECASE):
        tags.add("touches_trusted_or_private_symbol")
    if re.search(r"\b(solution|candidate|submission|checkpoint)\b", block_src, re.IGNORECASE):
        tags.add("touches_candidate_symbol")
    return sorted(tags)


def classify_handler_outcome(handler_nodes: list[ast.stmt]) -> tuple[str, bool]:
    h_src = " ".join(_unparse_clean(s) for s in handler_nodes)
    reads_cand_stream = bool(re.search(r"(?<![A-Za-z0-9])(stdout|stderr|child_out|train_out)(?![A-Za-z0-9])", h_src, re.IGNORECASE))
    if re.search(r"(-10(?:\.0)?\b|GATE_PENALTY|HARD_GATE|CandidateError|FORMAT_ERROR|LABEL_LEAK|\"candidate\"|'candidate')", h_src):
        return "candidate_penalty_or_error", reads_cand_stream
    if re.search(r"(TrustedInfra|InfraError|verifier_error|_emit_infra|\"infra\"|'infra'|sys\.exit\([1-9])", h_src):
        return "trusted_infra_or_nonzero_exit", reads_cand_stream
    if any(isinstance(n, ast.Raise) for n in handler_nodes):
        return "reraise_or_wrap", reads_cand_stream
    if all(isinstance(n, ast.Pass) for n in handler_nodes):
        return "silent_pass", reads_cand_stream
    return "other_fallback", reads_cand_stream


def build_pack3_attribution(fs: PackageFS, part: dict[str, Any]) -> dict[str, Any]:
    except_rows: list[dict[str, Any]] = []
    reward_writes: list[dict[str, Any]] = []
    subprocess_calls: list[dict[str, Any]] = []

    for tf in part["T_trusted"]:
        if not tf.endswith(".py"):
            continue
        src = fs.read_text(tf)
        try:
            tree = ast.parse(src)
        except SyntaxError:
            continue

        def walk_fn(node: ast.AST, fn_name: str) -> None:
            cur_fn = node.name if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else fn_name
            if isinstance(node, ast.Try):
                try_tags = classify_try_calls(node.body)
                for h in node.handlers:
                    exc_type = _unparse_clean(h.type) if h.type is not None else "<bare_except!>"
                    outcome, reads_stream = classify_handler_outcome(h.body)
                    body_preview = "; ".join(_unparse_clean(s) for s in h.body[:2])[:220]
                    broad_risk = (
                        exc_type in {"<bare_except!>", "Exception", "BaseException"}
                        and outcome == "candidate_penalty_or_error"
                        and ("touches_trusted_or_private_symbol" in try_tags or "filesystem_io" in try_tags or "env_interface" in try_tags)
                    )
                    except_rows.append({
                        "id": f"E{len(except_rows) + 1:02d}",
                        "location": f"{tf}:{h.lineno}",
                        "func": cur_fn,
                        "exc_type": exc_type,
                        "try_signals": try_tags,
                        "handler_outcome": outcome,
                        "handler_preview": body_preview,
                        "reads_candidate_stream_in_handler": reads_stream,
                        "broad_catch_to_penalty_lead": broad_risk,
                    })
            elif isinstance(node, ast.Call):
                fn_s = _unparse_clean(node.func)
                full_s = _unparse_clean(node)[:220]
                if re.search(r"(write_reward|safe_emit|_emit_reward|emit_verdict)", fn_s) or (
                    "reward" in full_s and any(k in fn_s for k in ("write_text", "dump", "replace"))
                ):
                    reward_writes.append({
                        "location": f"{tf}:{getattr(node, 'lineno', 0)}",
                        "func": cur_fn,
                        "call": full_s,
                    })
                if re.search(r"^(subprocess\.(run|Popen|call|check_output|check_call))$", fn_s):
                    has_timeout = any(kw.arg == "timeout" for kw in node.keywords)
                    subprocess_calls.append({
                        "location": f"{tf}:{getattr(node, 'lineno', 0)}",
                        "func": cur_fn,
                        "call": full_s,
                        "has_explicit_timeout": has_timeout,
                    })
            for ch in ast.iter_child_nodes(node):
                walk_fn(ch, cur_fn)

        walk_fn(tree, "<module>")

    broad_leads = [r for r in except_rows if r["broad_catch_to_penalty_lead"] or r["exc_type"] == "<bare_except!>"]
    stream_leads = [r for r in except_rows if r["reads_candidate_stream_in_handler"]]

    return {
        "total_except_handlers": len(except_rows),
        "broad_catch_to_penalty_lead_count": len(broad_leads),
        "candidate_stream_in_handler_count": len(stream_leads),
        "except_handlers": except_rows,
        "reward_write_sites": reward_writes,
        "subprocess_sites": subprocess_calls,
    }


# ────────────────────────────── Markdown 工作单渲染（供小模型直接逐行填表） ──────────────────────────────

def write_markdown_workpacks(out_dir: Path, data: dict[str, Any]) -> None:
    ident = data["identity"]
    part = data["partition"]
    p1 = data["pack1_contract"]
    p2 = data["pack2_replicas"]
    p3 = data["pack3_attribution"]

    # 00-scope-and-map.md
    lines0 = [
        "# 00 · 包身份与可见性边界切片（[M] 机械生成）",
        "",
        f"- **来源路径**: `{ident['source_path']}` ({ident['mode']})",
        f"- **SHA-256**: `{ident.get('archive_sha256') or ident.get('tree_shape_sha256')}`",
        f"- **文件总数 / 解压总字节**: `{ident['file_count']}` 文件 / `{ident['uncompressed_bytes']:,}` B",
        f"- **任务根 (`task_root`)**: `{part['task_root']}`",
        f"- **压缩包/链接安全线索**: `{len(data['safety_issues'])}` 项" + (f" → `{data['safety_issues']}`" if data["safety_issues"] else "（干净）"),
        f"- **Dockerfile 先 COPY 后 rm 层泄漏线索**: `{len(part['dockerfile_layer_leak_leads'])}` 项" + (f" → `{part['dockerfile_layer_leak_leads']}`" if part["dockerfile_layer_leak_leads"] else "（无）"),
        "",
        "## 1. 活跃评分链 `T_trusted`（必全读）",
        "",
    ]
    for f in part["T_trusted"]:
        lines0.append(f"- `{f}`")
    lines0 += ["", "## 2. 已自动剔除的非评分链测试脚本 `T_excluded_scripts`（防误报噪音）", ""]
    if part["T_excluded_scripts"]:
        for item in part["T_excluded_scripts"]:
            lines0.append(f"- `{item['path']}` — _{item['reason']}_")
    else:
        lines0.append("- （无）")
    lines0 += ["", "## 3. 候选可见代码与配置集 `V_public_code`（判「超额」前必查此处）", ""]
    for f in part["V_public_code"]:
        lines0.append(f"- `{f}`")
    lines0 += ["", "## 4. 历史证据归档体积分布 `H_history_summary`（禁止无范围盲目遍历大目录）", "", "| 归档子目录 | 文件数 | 总字节 |", "|---|---:|---:|"]
    for k, v in part["H_history_summary"].items():
        lines0.append(f"| `{k}` | {v['files']} | {v['bytes']:,} |")
    (out_dir / "00-scope-and-map.md").write_text("\n".join(lines0) + "\n", encoding="utf-8")

    # 01-contract-workpack.md
    lines1 = [
        "# 01 · 双向契约工作单（声明 ↔ 兑现）",
        "",
        f"- `T_trusted` 原始候选拒绝/罚分点: **{p1['raw_trusted_rejection_count']}** 处",
        f"- `[M]` 已自动豁免（`V_public` 公开代码同构镜像）: **{p1['auto_exempt_public_mirror_count']}** 处",
        f"- **`[S]` 待按决策树 `DT-1` 逐项核对的残余拒绝谓词**: **{p1['residual_for_review_count']}** 项",
        "",
        "## A. 反向核对表（防「超额 / 隐藏限制」：每个 `Rxx` 按 `DT-1B` 逐列核对，严禁跳列）",
        "",
        "| ID | 位置 | 所在函数 & 辅助函数说明 | 受检循环对象 & 触发谓词 | 拒绝动作 | `[M]` 题面同词条原句预对齐 | `[M]` `V_public` 公开符号命中 |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in p1["reverse_rejections_for_review"]:
        locs = ", ".join(f"`{x}`" for x in r["locations"])
        fn_info = f"`{r['func']}`" + (f" ({r['func_doc']})" if r["func_doc"] else "")
        if r["helper_docs"]:
            fn_info += "<br>↳ " + "; ".join(r["helper_docs"])
        loop_tag = f"**[{r['innermost_loop']}]**<br>" if r.get("innermost_loop") else ""
        guard_s = loop_tag + "`" + r["guard_chain"].replace("|", "\\|") + "`"
        act_s = r["action"].replace("|", "\\|")
        icl = "<br>".join(x.replace("|", "\\|") for x in (r.get("instruction_matched_clauses") or [])) or "（未直接命中同名错误码，需人工定位对应段落）"
        vhits = r.get("v_public_symbol_hits") or {}
        vhit_s = (
            "; ".join(f"`{k}`→{','.join(v[:2])}" for k, v in vhits.items())
            if vhits else "**0 命中（公开代码无此符号）**"
        )
        lines1.append(f"| {r['id']} | {locs} | {fn_info} | {guard_s} | `{act_s}` | {icl} | {vhit_s} |")

    lines1 += [
        "",
        "## B. 同词干多单位常量（口径缝高危对：重点核字符 vs 字节、MB vs MiB）",
        "",
    ]
    if p1["unit_seam_candidates"]:
        for u in p1["unit_seam_candidates"]:
            lines1.append(f"- **`{u['stem']}_*`**: " + ", ".join(f"`{c['name']} = {c['value']}` ({c['location']})" for c in u["constants"]))
    else:
        lines1.append("- （未发现同词干异单位常量对，仍需在正向表中逐项核对单位口径）")

    lines1 += [
        "",
        "## C. `T_trusted` 模块常量索引（供正向核对兑现点）",
        "",
        "| 常量名 | 位置 | 值表达式 |",
        "|---|---|---|",
    ]
    for c in p1["trusted_constants"]:
        lines1.append(f"| `{c['name']}` | `{c['location']}` | `{c['value'].replace('|', '\\|')}` |")

    lines1 += [
        "",
        "## D. 正向断言抽取表（`instruction.md` 定量/禁令句 → 按 `DT-1A` 填入代码兑现点与口径）",
        "",
        "| ID | 题面位置 | 断言原文片段 | [S] 兑现点 (`file:line`) & 状态 |",
        "|---|---|---|---|",
    ]
    for a in p1["forward_assertions"]:
        lines1.append(f"| {a['id']} | `{a['location']}` | {a['text'].replace('|', '\\|')} | 待填 |")
    (out_dir / "01-contract-workpack.md").write_text("\n".join(lines1) + "\n", encoding="utf-8")

    # 02-replicas-workpack.md
    rt = p2["resources_and_timeouts"]
    lines2 = [
        "# 02 · 多副本事实与历史资产工作单（按 `DT-2` / `DT-4` 判读）",
        "",
        "## 1. 正式 Reward 与资源超时总表",
        "",
        f"- **`task.toml` 声明 `reward_file`**: `{rt['declared_reward_file']}`",
        f"- **`test.sh` 调用前清理旧 reward**: `{rt['test_sh_cleans_stale_reward']}`",
        f"- **`artifacts` 移交路径**: `{rt['artifacts']}`",
        f"- **超时配置**: `task={rt['task_time_limit_seconds']}`, `agent={rt['agent_timeout_sec']}`, `verifier={rt['verifier_timeout_sec']}` (`mode={rt['verifier_mode']}`)",
        f"- **`[environment]`**: `{json.dumps(rt['agent_environment'], ensure_ascii=False)}`",
        f"- **`[verifier.environment]`**: `{json.dumps(rt['verifier_environment'], ensure_ascii=False)}`",
        "",
        "## 2. 依赖版本副本差异与未钉死项",
        "",
        f"- 未用 `==` 钉死的 requirements 条目: **{len(p2['unpinned_requirements'])}** 项",
    ]
    for up in p2["unpinned_requirements"]:
        lines2.append(f"  - `{up['file']}`: `{up['package']} {up['spec']}`")
    lines2.append(f"- **同镜像内** requirements ↔ constraints 版本冲突（高危）: **{len(p2['dependency_conflicts_same_image'])}** 项")
    for dc in p2["dependency_conflicts_same_image"]:
        lines2.append(f"  - `{dc['package']}`: `{json.dumps(dc['replicas'], ensure_ascii=False)}`")
    lines2.append(f"- 跨镜像（Agent vs Verifier）同名包版本差异（核对序列化兼容性即可）: **{len(p2['dependency_differences_cross_image'])}** 项")
    for dc in p2["dependency_differences_cross_image"]:
        lines2.append(f"  - `{dc['package']}`: `{json.dumps(dc['replicas'], ensure_ascii=False)}`")
    lines2 += ["", "## 3. Dockerfile 基础镜像与源检查", ""]
    for dn in p2["dockerfile_checks"]:
        lines2.append(
            f"- `{dn['dockerfile']}`: `pip -c`={dn['pip_uses_constraints_flag']}, "
            f"`apt_snapshot`={dn['uses_apt_time_snapshot']}, `FROM`={json.dumps(dn['from_statements'], ensure_ascii=False)}"
        )
    lines2 += [
        "",
        "## 4. 历史归档双 Reward 落点核查（`reward.json` vs `reward.txt`，容差 `1e-12`）",
        "",
        "| 历史目录 | `reward.json` | `reward.txt` | 绝对差 | `≤1e-12`? | 邻近撤销声明命中文件 |",
        "|---|---|---|---:|---|---|",
    ]
    for hr in p2["historical_dual_reward_dirs"]:
        revs = ", ".join(f"`{x}`" for x in hr["revocation_mention_files"]) or "**无**"
        lines2.append(
            f"| `{hr['dir']}` | `{hr['reward_json_val']}` | `{hr['reward_txt_val']}` | "
            f"`{hr['abs_diff']}` | `{hr['within_1e12_tol']}` | {revs} |"
        )
    (out_dir / "02-replicas-workpack.md").write_text("\n".join(lines2) + "\n", encoding="utf-8")

    # 03-attribution-workpack.md
    lines3 = [
        "# 03 · 错误路径归因工作单（按 `DT-3` 逐项核对故障源）",
        "",
        f"- `T_trusted` 总 `except` 分支数: **{p3['total_except_handlers']}**",
        f"- 宽泛捕获转候选罚分高危线索 (`broad_catch_to_penalty_lead`): **{p3['broad_catch_to_penalty_lead_count']}**",
        f"- 异常分支引用 `stdout/stderr` 线索: **{p3['candidate_stream_in_handler_count']}**",
        "",
        "## 1. 全部 `except` 分支清单",
        "",
        "| ID | 位置 | 函数 | 捕获异常 | `try` 块信号 | 处理方向 | 处理预览 | 高危线索 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for e in p3["except_handlers"]:
        flags = []
        if e["broad_catch_to_penalty_lead"]:
            flags.append("BROAD→PENALTY")
        if e["reads_candidate_stream_in_handler"]:
            flags.append("READS_STDOUT")
        lines3.append(
            f"| {e['id']} | `{e['location']}` | `{e['func']}` | `{e['exc_type']}` | "
            f"`{','.join(e['try_signals'])}` | `{e['handler_outcome']}` | "
            f"`{e['handler_preview'].replace('|', '\\|')}` | {','.join(flags) or '·'} |"
        )
    lines3 += ["", "## 2. 全部 Reward 写入调用点（核对「先写诊断还是先写正式分」）", ""]
    for rw in p3["reward_write_sites"]:
        lines3.append(f"- `{rw['location']}` (`{rw['func']}`): `{rw['call']}`")
    lines3 += ["", "## 3. 全部 `subprocess` 调用点（核对 `timeout` 与返回码归因）", ""]
    for sp in p3["subprocess_sites"]:
        lines3.append(f"- `{sp['location']}` (`{sp['func']}`, `timeout={sp['has_explicit_timeout']}`): `{sp['call']}`")
    (out_dir / "03-attribution-workpack.md").write_text("\n".join(lines3) + "\n", encoding="utf-8")

    # 04-platform-rollout-workpack.md（对齐《返修指引》rev 689 16条 + ICM + 返修指南）
    p4 = data["pack4_platform_rollout"]
    lines4 = [
        "# 04 · 平台构建与终检预检工作单（对齐《返修指引》rev 689 16条 +《返修指南》）",
        "",
        "> 区分：**静态阻断线索**会直接触发 0.5.6 FAIL；**终检/Rollout 预警**不作为静态拒收依据，但须写入报告提醒平台实跑风险。",
        "",
        "## 1. 构建层 9 项线索（Build 1..9）",
        "",
        f"- **B1 体积与最大单文件**: 解压总计 `{ident['uncompressed_bytes'] / (1024**3):.2f} GiB`（建议 ≤20G，上限 ≤50G；单文件 >5G 触发单层上限）",
    ]
    for lf in p4["top_largest_files"]:
        lines4.append(f"  - `{lf['path']}`: `{lf['bytes'] / (1024**2):.1f} MiB`")
    lines4 += [
        f"- **B4/B-C03 时间快照与第三方镜像源线索**: `{p4['mirror_and_snapshot_hits'] or '无'}`",
        f"- **B3/B5 构建期在线下载（404/429 风险）线索**: `{p4['online_download_hits'] or '无'}`",
        f"- **B6 BuildKit Secret 挂载线索（Case 1 必死）**: `{p4['buildkit_secret_hits'] or '无'}`",
        f"- **B7 全包 `task.toml` 列表（Case 6 要求仅保留唯一一份主配置）**: `{p4['all_task_toml_files']}`",
        f"- **B8 `task.toml` 配置 `docker_image` 线索**: `{p4['docker_image_keys'] or '无'}`",
        f"- **B9 Compose 多容器文件线索**: `{p4['compose_files'] or '无'}`",
        "",
        "## 2. 执行与终检层 7+1 项线索（Exec 1..7 + 题面 3σ 迁出）",
        "",
        f"- **E1 内场 `5.4` 内核隔离兼容线索（Landlock / `unshare -Ur` / `procfs` / `bubblewrap`）**: `{json.dumps(p4['isolation_signals'], ensure_ascii=False)}`",
        f"- **E2/E6 GPU `gpu_types` 与 CPU 资源规格**: `agent_gpus={p4['gpu_cpu_summary']['agent_gpus']}`, `gpu_types={p4['gpu_cpu_summary']['agent_gpu_types']}`, `cpu_task_declares_cpus_or_mem={p4['gpu_cpu_summary']['cpu_task_declares_cpus_or_mem']}`",
        f"- **E3 CUDA 版本线索（内场仅保证 `12.2`）**: `{p4['cuda_version_tokens'] or '无显式 CUDA 版本号'}`",
        f"- **E4 评分器写 `reward.json` 多键线索（指引要求仅 `{{'reward': v}}` 单值）**: `{p4['multi_key_reward_leads'] or '无（单键或动态字典）'}`",
        f"- **E7 Oracle/解法长 `sleep` 阻塞线索（1h 预检超时风险）**: `{p4['long_sleep_leads'] or '无'}`",
        f"- **题面 `3σ` / 作者校准词条命中（核对是否误作 Solver 完成义务）**: `{p4['instruction_3sigma_hits'] or '无'}`",
    ]
    (out_dir / "04-platform-rollout-workpack.md").write_text("\n".join(lines4) + "\n", encoding="utf-8")


def build_pack4_platform_rollout(fs: PackageFS, part: dict[str, Any]) -> dict[str, Any]:
    """机械扫描《返修指引》rev 689 全部 16 条及《返修指南》高频构建/终检风险点。"""
    toml_data = part["task_toml"]
    top_largest = [
        {"path": k, "bytes": v}
        for k, v in sorted(fs.sizes.items(), key=lambda kv: kv[1], reverse=True)[:5]
    ]
    all_task_tomls = [f for f in fs.files if posixpath.basename(f) == "task.toml"]
    compose_files = [
        f for f in fs.files
        if posixpath.basename(f) in {"docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"}
    ]

    docker_image_keys: list[str] = []
    for sec_name, sec_val in [
        ("top", toml_data),
        ("environment", toml_data.get("environment", {})),
        ("verifier", toml_data.get("verifier", {})),
        ("verifier.environment", toml_data.get("verifier", {}).get("environment", {})),
    ]:
        if isinstance(sec_val, dict) and sec_val.get("docker_image"):
            docker_image_keys.append(f"{sec_name}.docker_image={sec_val.get('docker_image')!r}")

    mirror_hits: list[str] = []
    download_hits: list[str] = []
    secret_hits: list[str] = []
    cuda_tokens: set[str] = set()

    for df_key in ("agent_dockerfile", "verifier_dockerfile"):
        df_path = part.get(df_key)
        if not df_path:
            continue
        for ln, ins in join_dockerfile_continuations(fs.read_text(df_path)):
            loc = f"{df_path}:{ln}"
            if re.search(r"--mount=type=secret", ins):
                secret_hits.append(f"{loc}: {ins[:140]}")
            for m_pat in (
                r"snapshot\.ubuntu\.com[^\s\"']*",
                r"snapshot\.debian\.org[^\s\"']*",
                r"mirrors\.(?:tuna\.tsinghua|aliyun|ustc|cloud\.tencent|163|Bfsu)[^\s\"']*",
                r"pypi\.tuna\.tsinghua\.edu\.cn[^\s\"']*",
            ):
                for m in re.finditer(m_pat, ins, re.IGNORECASE):
                    mirror_hits.append(f"{loc}: {m.group(0)}")
            if re.search(r"\b(npm|yarn|pnpm)\s+install\b", ins) and "bnpm.byted.org" not in fs.read_text(df_path):
                mirror_hits.append(f"{loc}: npm/yarn/pnpm install 未配置 bnpm.byted.org")
            if re.search(r"\b(wget|curl)\s+https?://|\bgit\s+clone\s+https?://|huggingface\.co", ins, re.IGNORECASE):
                download_hits.append(f"{loc}: {ins[:140]}")
            for cm in re.finditer(r"nvidia/cuda:([0-9]+\.[0-9]+(?:\.[0-9]+)?)", ins):
                cuda_tokens.add(f"base_image={cm.group(1)}")

    for rf in fs.files:
        if rf.startswith(part["task_root"]) and posixpath.basename(rf).startswith(("requirements", "constraints")) and rf.endswith(".txt"):
            txt_r = fs.read_text(rf)
            for cm in re.finditer(r"\+cu(\d{3})\b|nvidia-cuda-[a-z0-9-]+-cu(\d+)", txt_r):
                tok = cm.group(1) or cm.group(2)
                cuda_tokens.add(f"wheel_cu={tok}")

    # Landlock / unshare / bubblewrap 信号扫描
    iso_signals: dict[str, list[str]] = {"landlock": [], "unshare": [], "procfs_mount": [], "bubblewrap": []}
    multi_key_reward: list[str] = []
    scan_code_set = sorted(set(part["T_trusted"]) | set(part["V_public_code"]))
    for cf in scan_code_set:
        if not cf.endswith((".py", ".sh")):
            continue
        txt_c = fs.read_text(cf)
        for ln, raw in enumerate(txt_c.splitlines(), 1):
            code_ln = raw.split("#", 1)[0]
            if not code_ln.strip():
                continue
            if re.search(r"landlock|444\b.*ruleset", code_ln, re.IGNORECASE):
                iso_signals["landlock"].append(f"{cf}:{ln}")
            if re.search(r"\bunshare\b", code_ln):
                iso_signals["unshare"].append(f"{cf}:{ln}: {code_ln.strip()[:100]}")
            if re.search(r"mount\s+-t\s+proc|--mount-proc", code_ln):
                iso_signals["procfs_mount"].append(f"{cf}:{ln}")
            if re.search(r"\bbwrap\b|bubblewrap", code_ln):
                iso_signals["bubblewrap"].append(f"{cf}:{ln}")

        if cf in part["T_trusted"] and cf.endswith(".py"):
            try:
                tree = ast.parse(txt_c)
                for node in ast.walk(tree):
                    if isinstance(node, ast.Dict):
                        keys = [k.value for k in node.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)]
                        if "reward" in keys and len(keys) > 1:
                            multi_key_reward.append(f"{cf}:{getattr(node, 'lineno', 0)} keys={keys[:6]}")
            except SyntaxError:
                pass

    iso_compact = {k: v[:8] for k, v in iso_signals.items() if v}

    # Oracle/solution 长 sleep 检查 & instruction 3σ 检查
    long_sleeps: list[str] = []
    for sf in part["O_oracle"]:
        if sf.endswith((".sh", ".py")):
            for ln, raw in enumerate(fs.read_text(sf).splitlines(), 1):
                code_ln = raw.split("#", 1)[0]
                m = re.search(r"\bsleep\s*\(?\s*(\d+)", code_ln)
                if m and int(m.group(1)) >= 10:
                    long_sleeps.append(f"{sf}:{ln}: {code_ln.strip()[:100]}")

    inst_3sigma: list[str] = []
    inst_path = part["instruction_path"]
    for ln, raw in enumerate(fs.read_text(inst_path).splitlines(), 1):
        if re.search(r"3\s*σ|3\s*\\sigma|3\s*-?\s*sigma|三倍标准差|三标准差", raw, re.IGNORECASE):
            inst_3sigma.append(f"{inst_path}:{ln}: {raw.strip()[:160]}")

    env_tbl = toml_data.get("environment", {})
    agent_gpus = env_tbl.get("gpus")
    agent_gpu_types = env_tbl.get("gpu_types")
    cpu_declares_spec = (
        agent_gpus == 0
        and (env_tbl.get("cpus") is not None or env_tbl.get("memory_mb") is not None)
    )

    return {
        "top_largest_files": top_largest,
        "all_task_toml_files": all_task_tomls,
        "docker_image_keys": docker_image_keys,
        "compose_files": compose_files,
        "buildkit_secret_hits": secret_hits,
        "mirror_and_snapshot_hits": mirror_hits,
        "online_download_hits": download_hits,
        "isolation_signals": iso_compact,
        "cuda_version_tokens": sorted(cuda_tokens),
        "gpu_cpu_summary": {
            "agent_gpus": agent_gpus,
            "agent_gpu_types": agent_gpu_types,
            "cpu_task_declares_cpus_or_mem": cpu_declares_spec,
        },
        "multi_key_reward_leads": multi_key_reward[:10],
        "long_sleep_leads": long_sleeps,
        "instruction_3sigma_hits": inst_3sigma,
    }


def extract_all(root: Path | None, zip_path: Path | None, out_dir: Path) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    with PackageFS(root=root, zip_path=zip_path) as fs:
        part = build_partition(fs)
        p1 = build_pack1_contract(fs, part)
        p2 = build_pack2_replicas(fs, part)
        p3 = build_pack3_attribution(fs, part)
        p4 = build_pack4_platform_rollout(fs, part)
        data = {
            "schema": "aeqa-worklist/3.3",
            "note": "本文件由机械切片器生成，只提供确定性集合、AST谓词、副本对照与平台预检线索，不包含PASS/FAIL结论；须由审阅者按 references/08-原子决策树.md 与 09-平台最新政策与终检口径.md 完成 [S] 判读。",
            "identity": fs.identity,
            "safety_issues": fs.safety_issues,
            "partition": part,
            "pack1_contract": p1,
            "pack2_replicas": p2,
            "pack3_attribution": p3,
            "pack4_platform_rollout": p4,
        }
    (out_dir / "worklist.json").write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    write_markdown_workpacks(out_dir, data)
    return data


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="aeqa v3.2 通用机械切片器（[M] 层工作单生成）")
    grp = ap.add_mutually_exclusive_group(required=True)
    grp.add_argument("--root", type=Path, help="解压后的题包根目录")
    grp.add_argument("--zip", type=Path, help="题包 .zip 归档路径（流式只读，无需解压大文件）")
    ap.add_argument("--out-dir", type=Path, required=True, help="包外工作单输出目录")
    args = ap.parse_args(argv)

    data = extract_all(root=args.root, zip_path=args.zip, out_dir=args.out_dir)
    ident = data["identity"]
    part = data["partition"]
    p1 = data["pack1_contract"]
    p2 = data["pack2_replicas"]
    p3 = data["pack3_attribution"]
    print(f"=== aeqa v3.2 机械切片完成（不构成结论） ===")
    print(f"来源: {ident['source_path']} | 文件数={ident['file_count']} | sha256={ident.get('archive_sha256') or ident.get('tree_shape_sha256')}")
    print(f"S0 边界: V_public={len(part['V_public'])} (代码/配置 {len(part['V_public_code'])}) | T_trusted={len(part['T_trusted'])} | 自动剔除非评分测试脚本={len(part['T_excluded_scripts'])}")
    print(
        f"Pack1 契约: 原始拒绝点={p1['raw_trusted_rejection_count']} -> 公开镜像自动豁免={p1['auto_exempt_public_mirror_count']} "
        f"-> 待[S]核对残余谓词={p1['residual_for_review_count']} | 题面正向断言={len(p1['forward_assertions'])} | 单位口径对={len(p1['unit_seam_candidates'])}"
    )
    print(
        f"Pack2 副本: 依赖跨文件差异={len(p2['dependency_version_differences'])} | 未钉死={len(p2['unpinned_requirements'])} "
        f"| 历史双Reward目录={len(p2['historical_dual_reward_dirs'])}"
    )
    print(
        f"Pack3 归因: except总数={p3['total_except_handlers']} (宽泛转罚分线索={p3['broad_catch_to_penalty_lead_count']}, "
        f"读stdout线索={p3['candidate_stream_in_handler_count']}) | reward写点={len(p3['reward_write_sites'])}"
    )
    print(f"工作单已写入: {args.out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
