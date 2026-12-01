#!/usr/bin/env python3
"""Shared utilities and data structures for AutoResearch QA outer & inner gates."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tarfile
import tempfile
from typing import Any
import zipfile

try:
    import tomllib
except ImportError:  # pragma: no cover
    tomllib = None  # type: ignore[assignment]


@dataclass
class GateFinding:
    gate: str
    check_id: str
    rule: str
    severity: str  # "P0" (blocking), "P1" (high rollout/static risk), "P2" (advisory)
    title: str
    reason: str
    remediation: str
    evidence: list[str] = field(default_factory=list)
    responsibility: str = "author"
    track: str = "static_056"  # "static_056" (0.5.6 L0 + project required) | "rollout_rev689" (innerfield build/rollout)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class TaskBundle:
    input_path: Path
    source_root: Path
    task_root: Path  # absolute path to workspace/harbor_task (or detected task dir)
    rel_task_root: str  # relative posix path from source_root
    files: list[Path]  # all regular files under source_root
    rel_files: list[str]  # sorted posix paths relative to source_root
    task_toml_path: Path | None
    task_config: dict[str, Any]
    temp_dir: tempfile.TemporaryDirectory[str] | None = None
    file_modes: dict[str, int] = field(default_factory=dict)

    def rel(self, path: Path) -> str:
        return path.resolve().relative_to(self.source_root.resolve()).as_posix()

    def read_text_safe(self, path: Path, max_bytes: int = 2 * 1024 * 1024) -> str | None:
        try:
            if not path.is_file() or path.stat().st_size > max_bytes:
                return None
            return path.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            return None

    def cleanup(self) -> None:
        if self.temp_dir is not None:
            self.temp_dir.cleanup()
            self.temp_dir = None


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_toml_safe(path: Path | None) -> dict[str, Any]:
    if path is None or not path.is_file() or tomllib is None:
        return {}
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _detect_task_root(source_root: Path) -> Path:
    canonical = source_root / "workspace" / "harbor_task"
    if canonical.is_dir():
        return canonical
    if (source_root / "task.toml").is_file() and (source_root / "instruction.md").is_file():
        return source_root
    for candidate in sorted(source_root.rglob("task.toml")):
        if (candidate.parent / "instruction.md").is_file():
            return candidate.parent
    return canonical


MAX_ARCHIVE_FILES = 200_000
MAX_ARCHIVE_BYTES = 55 * 1024**3


def safe_extract_zip(zip_path: Path, dest: Path) -> None:
    """Safely extract a zip archive blocking Zip-Slip, absolute paths, symlinks, and zip bombs."""
    dest_resolved = dest.resolve()
    dest_resolved.mkdir(parents=True, exist_ok=True)
    total_bytes = 0
    with zipfile.ZipFile(zip_path) as zf:
        infos = zf.infolist()
        if len(infos) > MAX_ARCHIVE_FILES:
            raise ValueError(f"Zip archive exceeds max entry limit ({MAX_ARCHIVE_FILES}): {zip_path}")
        for info in infos:
            name = info.filename
            if "\\" in name:
                raise ValueError(f"Unsafe backslash in zip member path: {name!r}")
            rel = Path(name)
            if rel.is_absolute() or ".." in rel.parts:
                raise ValueError(f"Zip-Slip path traversal blocked: {name!r}")
            # Reject Unix symlinks (mode 0o120000 stored in upper 16 bits of external_attr)
            unix_mode = (info.external_attr >> 16) & 0o170000
            if unix_mode == 0o120000:
                raise ValueError(f"Unsafe symlink inside zip archive blocked: {name!r}")
            target = (dest_resolved / rel).resolve()
            if target != dest_resolved and not target.is_relative_to(dest_resolved):
                raise ValueError(f"Zip-Slip target escape blocked: {name!r}")
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            total_bytes += info.file_size
            if total_bytes > MAX_ARCHIVE_BYTES:
                raise ValueError(f"Zip unpacked size exceeds limit ({MAX_ARCHIVE_BYTES} bytes): {zip_path}")
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, target.open("wb") as dst:
                shutil.copyfileobj(src, dst, 1024 * 1024)
            perm = (info.external_attr >> 16) & 0o777
            if perm:
                try:
                    os.chmod(target, perm)
                except OSError:
                    pass


def safe_extract_tar(tar_path: Path, dest: Path) -> None:
    """Safely extract a tar archive blocking Tar-Slip, symlinks, device nodes, and bombs."""
    dest_resolved = dest.resolve()
    dest_resolved.mkdir(parents=True, exist_ok=True)
    total_bytes = 0
    file_count = 0
    with tarfile.open(tar_path) as tf:
        for member in tf:
            file_count += 1
            if file_count > MAX_ARCHIVE_FILES:
                raise ValueError(f"Tar archive exceeds max entry limit ({MAX_ARCHIVE_FILES}): {tar_path}")
            if "\\" in member.name:
                raise ValueError(f"Unsafe backslash in tar member path: {member.name!r}")
            rel = Path(member.name)
            if rel.is_absolute() or ".." in rel.parts:
                raise ValueError(f"Tar-Slip path traversal blocked: {member.name!r}")
            if not (member.isfile() or member.isdir()):
                raise ValueError(f"Unsafe symlink/special file inside tar archive blocked: {member.name!r}")
            target = (dest_resolved / rel).resolve()
            if target != dest_resolved and not target.is_relative_to(dest_resolved):
                raise ValueError(f"Tar-Slip target escape blocked: {member.name!r}")
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            total_bytes += member.size
            if total_bytes > MAX_ARCHIVE_BYTES:
                raise ValueError(f"Tar unpacked size exceeds limit ({MAX_ARCHIVE_BYTES} bytes): {tar_path}")
            target.parent.mkdir(parents=True, exist_ok=True)
            extracted = tf.extractfile(member)
            if extracted is not None:
                with extracted, target.open("wb") as dst:
                    shutil.copyfileobj(extracted, dst, 1024 * 1024)


def strip_python_docstrings_and_comments(text: str) -> str:
    """Preserve line numbers while blanking out Python triple-quoted strings and # comments."""
    no_triple = re.sub(
        r'"""[\s\S]*?"""|\'\'\'[\s\S]*?\'\'\'',
        lambda m: "\n" * m.group(0).count("\n"),
        text,
    )
    out_lines: list[str] = []
    for line in no_triple.splitlines():
        if line.lstrip().startswith("#"):
            out_lines.append("")
        else:
            out_lines.append(line)
    return "\n".join(out_lines)


def load_bundle(input_path: Path, prepared_source_root: Path | None = None) -> TaskBundle:
    input_path = input_path.expanduser().resolve()
    temp_obj: tempfile.TemporaryDirectory[str] | None = None

    if prepared_source_root is not None and prepared_source_root.is_dir():
        source_root = prepared_source_root.resolve()
    elif input_path.is_dir():
        source_root = input_path
    elif zipfile.is_zipfile(input_path):
        temp_obj = tempfile.TemporaryDirectory(prefix="ar_qa_bundle_")
        source_root = Path(temp_obj.name) / "source"
        safe_extract_zip(input_path, source_root)
    elif tarfile.is_tarfile(input_path):
        temp_obj = tempfile.TemporaryDirectory(prefix="ar_qa_bundle_")
        source_root = Path(temp_obj.name) / "source"
        safe_extract_tar(input_path, source_root)
    else:
        raise ValueError(f"Unsupported bundle input (expected directory, .zip, or .tar*): {input_path}")

    # Unwrap single top-level wrapper folder if it contains workspace/harbor_task inside it
    entries = [p for p in source_root.iterdir() if p.name != "__MACOSX"]
    if (
        len(entries) == 1
        and entries[0].is_dir()
        and not (source_root / "workspace").exists()
        and ((entries[0] / "workspace").exists() or (entries[0] / "task.toml").exists())
    ):
        source_root = entries[0].resolve()

    task_root = _detect_task_root(source_root).resolve()
    rel_task_root = (
        task_root.relative_to(source_root).as_posix()
        if task_root.is_relative_to(source_root) and task_root != source_root
        else "."
    )

    files: list[Path] = []
    rel_files: list[str] = []
    file_modes: dict[str, int] = {}
    zip_modes_raw: dict[str, int] = {}
    if zipfile.is_zipfile(input_path):
        try:
            with zipfile.ZipFile(input_path) as zf:
                raw_entries = [i for i in zf.infolist() if not i.is_dir() and not i.filename.startswith("__MACOSX/")]
                top_dirs = {Path(i.filename).parts[0] for i in raw_entries if len(Path(i.filename).parts) > 1}
                strip_top = (
                    len(top_dirs) == 1
                    and next(iter(top_dirs)) != "workspace"
                )
                for i in raw_entries:
                    perm = (i.external_attr >> 16) & 0o777
                    if perm:
                        parts = Path(i.filename).parts
                        norm_rel = Path(*parts[1:]).as_posix() if (strip_top and len(parts) > 1) else Path(*parts).as_posix()
                        zip_modes_raw[norm_rel] = perm
        except Exception:
            pass

    for p in sorted(source_root.rglob("*")):
        if p.is_symlink() or not p.is_file():
            continue
        rel = p.relative_to(source_root).as_posix()
        files.append(p)
        rel_files.append(rel)
        if rel in zip_modes_raw:
            file_modes[rel] = zip_modes_raw[rel]
        else:
            try:
                file_modes[rel] = p.stat().st_mode & 0o777
            except OSError:
                pass

    toml_path = task_root / "task.toml" if (task_root / "task.toml").is_file() else None
    cfg = parse_toml_safe(toml_path)
    return TaskBundle(
        input_path=input_path,
        source_root=source_root,
        task_root=task_root,
        rel_task_root=rel_task_root,
        files=files,
        rel_files=rel_files,
        task_toml_path=toml_path,
        task_config=cfg,
        temp_dir=temp_obj,
        file_modes=file_modes,
    )


def line_number_for_offset(text: str, offset: int) -> int:
    return text.count("\n", 0, max(0, offset)) + 1


def find_regex_lines(text: str, pattern: str | re.Pattern[str], flags: int = 0) -> list[tuple[int, str]]:
    rx = re.compile(pattern, flags) if isinstance(pattern, str) else pattern
    hits: list[tuple[int, str]] = []
    for idx, line in enumerate(text.splitlines(), start=1):
        if rx.search(line):
            hits.append((idx, line.strip()))
    return hits


def atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    shutil.move(str(tmp), str(path))
