#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""aeqa 3.0 通用静态门禁（profile 驱动）

与 v2.7 的根本区别：
  - v2.7：单一 default profile，把 2768 的常量（staged markers / contract_policy /
          best_method_selection）写死在代码里 ⇒ 对 0340/2001/0823 全部误报 FAIL
  - v3.0：每题一个 profile，声明「本题实际存在哪些结构」；gate 只跑
          applicable_rules，not_applicable_rules 输出 skipped（不计入 fail）

判定三态：
  pass     = 该规则成立
  fail     = 该规则不成立且 blocking
  skipped  = 本题不适用该规则（profile 声明）或缺少必要输入（不计 fail）
  manual   = 需要人工/运行时验证

用法：
  python3 -I scripts/gate30.py --root <包目录> [--profile auto0340|default] [--out x.json]
  python3 -I scripts/gate30.py --root <包目录> --auto-profile
"""
import argparse
import ast
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
# 兼容两种布局：仓库 scripts/gate30.py（父目录是仓库根）与档案根 gate30.py
REPO = HERE.parent if (HERE.parent / "config" / "profiles").is_dir() else HERE
PROFILES = REPO / "config" / "profiles"


# ────────────────────────────── 基础工具 ──────────────────────────────
def jload(p):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return {}


def txt(p):
    try:
        return Path(p).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def code_only(path_or_text, is_path=True):
    """去掉注释与 docstring 的 Python 源码（按 tokenize 剔除 COMMENT / 裸字符串）。"""
    import io as _io
    import tokenize as _tok
    src = txt(path_or_text) if is_path else path_or_text
    try:
        # 收集要删除的行：注释行 + docstring 跨越的行
        drop = set()
        for tok in _tok.generate_tokens(_io.StringIO(src).readline):
            if tok.type == _tok.COMMENT:
                drop.update(range(tok.start[0], tok.end[0] + 1))
        # docstring：模块/类/函数下第一个裸字符串（ast 定位）
        try:
            tree = ast.parse(src)
            for node in ast.walk(tree):
                body = getattr(node, "body", None)
                if not isinstance(body, list) or not body:
                    continue
                first = body[0]
                if (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
                        and isinstance(first.value.value, str)):
                    drop.update(range(first.lineno, (first.end_lineno or first.lineno) + 1))
        except SyntaxError:
            pass
        lines = src.split("\n")
        return "\n".join(l for i, l in enumerate(lines, 1) if i not in drop)
    except Exception:
        return "\n".join(l.split("#")[0] for l in src.split("\n"))


class Gate:
    def __init__(self, root: Path, profile: dict):
        self.root = root
        self.p = profile
        self.findings = []
        self.applicable = set(profile.get("applicable_rules") or [])
        self.not_applicable = set(profile.get("not_applicable_rules") or [])
        self.na_reason = profile.get("not_applicable_reason") or {}
        self.task = root / (profile.get("paths", {}).get("task") or "workspace/harbor_task")

    # ---- 结果登记 ----
    def add(self, rule, ok, reason, evidence, blocking=True, status=None):
        # 若该规则不在 applicable 里，自动降为 skipped
        if rule in self.not_applicable and rule not in self.applicable:
            self.findings.append({
                "rule": rule, "status": "skipped", "blocking": False,
                "reason": self.na_reason.get(rule) or self.na_reason.get("_default")
                          or "profile 声明本题不适用该规则",
                "evidence": f"profile={self.p.get('profile')}",
            })
            return
        if status is None:
            status = "pass" if ok else ("fail" if blocking else "manual")
        self.findings.append({
            "rule": rule, "status": status, "blocking": bool(blocking and status != "pass"),
            "reason": reason, "evidence": evidence,
        })

    def need(self, rule):
        """该规则是否需要跑（在 applicable 里）。"""
        return rule in self.applicable

    # ---- 1. task.toml 基本契约 ----
    def r_canonical_task_toml(self):
        if not self.need("canonical_task_toml"):
            return self.add("canonical_task_toml", True, "", "")
        toml = self.task / "task.toml"
        t = txt(toml)
        ok = bool(t) and "[environment]" in t
        self.add("canonical_task_toml", ok,
                 "task.toml 存在且含 [environment]" if ok else "task.toml 缺失或结构不全",
                 str(toml))

    def r_no_expert_docker_image(self):
        if not self.need("no_expert_docker_image"):
            return
        t = txt(self.task / "task.toml")
        # 只查有效行（非注释）
        code = "\n".join(l.split("#")[0] for l in t.split("\n"))
        bad = re.search(r"^\s*docker_image\s*=", code, re.M)
        self.add("no_expert_docker_image", not bad,
                 "task.toml 未硬编码 docker_image" if not bad else f"task.toml 仍配置 docker_image",
                 "workspace/harbor_task/task.toml")

    # ---- 2. reward 单落点 ----
    def r_single_formal_reward(self):
        if not self.need("single_formal_reward"):
            return
        t = txt(self.task / "task.toml")
        m = re.search(r'reward_file\s*=\s*"([^"]+)"', t)
        declared = m.group(1) if m else None
        # 2768 型：无 reward_file 声明，由 grader.py 直写 reward.json（平台已 PASS）
        grader_direct = bool(re.search(r'reward\.json', txt(self.task / "tests" / "grader.py")))
        # 当前 writer 是否写 reward.txt
        writes_txt = []
        for f in ("tests/test.sh", "tests/evaluate_verify.py", "tests/grader.py"):
            p = self.task / f
            if not p.exists():
                continue
            src = code_only(p)
            for i, line in enumerate(src.split("\n"), 1):
                if "reward.txt" not in line:
                    continue
                if re.search(r"\brm -f|unlink|删除|清理|剔除|FORBIDDEN|re\.compile|pattern", line):
                    continue
                if re.search(r'(>|>>|\bwrite\b|open\([^)]*["\']w)', line):
                    writes_txt.append(f"{f}:{i}")
        ok = ((declared and declared.endswith("reward.json")) or grader_direct) and not writes_txt
        self.add("single_formal_reward", bool(ok),
                 f"reward_file={declared} grader_direct={grader_direct}；写 reward.txt 路径 {len(writes_txt)} 处"
                 if not ok else "reward_file 指向 JSON 且无 reward.txt 写路径",
                 f"task.toml; writes_txt={writes_txt[:3]}")

    def r_no_reward_txt_publish(self):
        if not self.need("single_formal_reward"):
            return
        # 历史归档一致性（CS03 核心）
        self.r_historical_reward_consistent()

    def r_historical_reward_consistent(self):
        if not self.need("historical_reward_consistent"):
            return self.add("historical_reward_consistent", True, "", "")
        hits = []
        for ev in ("expert_evidence", "optimization_evidence"):
            base = self.root / ev
            if not base.is_dir():
                continue
            for dp, dn, fn in os.walk(base):
                names = set(fn)
                if "reward.txt" not in names:
                    continue
                js = next((n for n in names if n.startswith("reward") and n.endswith(".json")), None)
                if not js:
                    hits.append((os.path.relpath(dp, self.root), "only-txt", None, None))
                    continue
                try:
                    tv = float(txt(os.path.join(dp, "reward.txt")).strip())
                    jv = float(jload(os.path.join(dp, js)).get("reward"))
                except Exception:
                    hits.append((os.path.relpath(dp, self.root), "unparseable", None, None))
                    continue
                diff = abs(tv - jv)
                rel = diff / max(abs(jv), 1e-30)
                consistent = (diff <= 1e-12 or rel <= 1e-10)
                hits.append((os.path.relpath(dp, self.root), "both", tv, jv, diff, consistent))
        if not hits:
            self.add("historical_reward_consistent", True, "未发现历史 reward 双落点", "")
            return
        # 有不一致 → 检查是否已声明"非正式/撤销/唯一权威"
        bad = []
        for h in hits:
            where = h[0]
            if len(h) == 6 and not h[5]:
                # 找同目录或父目录的 README 是否声明
                declared = False
                for cand in (os.path.join(self.root, where, "README.md"),
                             os.path.join(self.root, where, "..", "README.md")):
                    r = txt(cand)
                    if any(k in r for k in ("唯一权威", "非正式", "撤销")):
                        declared = True
                        break
                # 排除明确标注为「历史模拟/非 NOP/superseded」的目录（平台不查）
                low = where.lower()
                exempt = any(k in low for k in ("simulation", "historical_docker", "superseded",
                                                "not_nop", "_retired", "历史"))
                if not declared and not exempt:
                    bad.append((where, h[2], h[3], h[4]))
        if bad:
            self.add("historical_reward_consistent", False,
                     f"历史 reward 双落点不一致且未声明撤销（{len(bad)} 处）: {bad[:2]}", "")
        else:
            self.add("historical_reward_consistent", True,
                     f"历史双落点 {len(hits)} 处，不一致项均已声明撤销/非正式", "")

    def r_nop_reward_authority_declared(self):
        if not self.need("nop_reward_authority_declared"):
            return
        # 找 NOP 目录
        nops = set()
        for dp, dn, fn in os.walk(self.root):
            parts = os.path.relpath(dp, self.root).split(os.sep)
            if not any("nop" in x.lower() for x in parts):
                continue
            has = any(f.startswith("reward") for f in fn)
            if has:
                for k in range(1, len(parts) + 1):
                    if any("nop" in x.lower() for x in parts[:k]):
                        nops.add(os.path.join(self.root, *parts[:k]))
                        break
        if not nops:
            self.add("nop_reward_authority_declared", True, "无 NOP Trial 目录", "")
            return
        ok = 0
        for d in nops:
            r = txt(os.path.join(d, "README.md"))
            if any(k in r for k in ("唯一权威", "非正式", "撤销")):
                ok += 1
        self.add("nop_reward_authority_declared", ok == len(nops),
                 f"NOP 目录 {len(nops)} 个、{ok} 个已声明权威/撤销",
                 f"{[os.path.relpath(d, self.root) for d in nops]}")

    # ---- 3. hard gate -10 ----
    def r_hard_gate_minus_10(self):
        if not self.need("hard_gate_minus_10"):
            return
        blob = ""
        for dp, dn, fn in os.walk(self.task / "tests"):
            for f in fn:
                fp = os.path.join(dp, f)
                if f.endswith(".py"):
                    blob += code_only(fp) + "\n"      # 剔除 docstring/注释
                elif f.endswith(".sh"):
                    # shell 只保留有效命令行：先剔除以 # 开头的行，再取行内 # 前部分
                    for l in txt(fp).split("\n"):
                        if l.strip().startswith("#"):
                            continue
                        blob += l.split("#")[0] + "\n"
        has_minus10 = bool(re.search(r"(-10\.?0?|GATE_PENALTY|−10)", blob))
        # 必须排除 -10 / -1.0e 等；只认「恰好 -1 或 -1.0」且后接非数字
        has_minus1_as_gate = bool(re.search(r"reward\s*[=:]\s*-1(?:\.0+)?(?![0-9.eE])", blob))
        self.add("hard_gate_minus_10", has_minus10 and not has_minus1_as_gate,
                 f"-10 出现={has_minus10}，裸 -1 门={has_minus1_as_gate}",
                 "tests/*")

    # ---- 4. 可信故障归因 ----
    def r_trusted_fault_no_score(self):
        if not self.need("trusted_fault_no_score"):
            return
        blob = ""
        for dp, dn, fn in os.walk(self.task / "tests"):
            for f in fn:
                if f.endswith(".py"):
                    blob += code_only(os.path.join(dp, f)) + "\n"
        # 可信故障「无分」的多种实现形态（各题不同，不能只认 sys.exit）：
        #   ① sys.exit(3/6/8/9)         — 2001/0823 型
        #   ② return 5/6/7/8（带诊断）  — 0340 型（main 返回码，由 test.sh 判 rc≠0 不发布）
        #   ③ raise TrustedInfraError   — 2001 型
        #   ④ 显式「不写 reward」标记
        has_infra_marker = bool(re.search(
            r"infra_failure|TrustedInfraError|INFRA_|is_infra|fault.*infrastructure|"
            r"probe_env_unavailable|TrustedFault", blob))
        has_noscore_exit = bool(
            re.search(r"sys\.exit\((?:2|3|5|6|7|8|9)\)", blob) or
            re.search(r"return\s+(?:2|5|6|7|8)\b", blob) or         # 0823/0340: rc 码
            re.search(r"_emit_infra_noscore|infra_noscore", blob) or  # 0823 专用函数
            re.search(r"TRUSTED_FAULT_CODES|NOT_READY|candidate_fault\s*=\s*False", blob) or  # 2768 专用
            re.search(r"不写(?:任何)?\s*reward|不产出\s*reward|未创建正式\s*reward|不发布\s*reward", blob)
        )
        # 0340 无 TrustedInfraError，但有「故障哨兵只写诊断 + return 6」范式
        ok = has_infra_marker and has_noscore_exit
        self.add("trusted_fault_no_score", ok,
                 f"infra 标记={has_infra_marker} 无分退出(exit/return/声明)={has_noscore_exit}",
                 "tests/*.py")

    def r_trusted_fault_infra_marked(self):
        if not self.need("trusted_fault_infra_marked"):
            return
        self.r_trusted_fault_no_score()

    def r_trusted_startup_failure_infra(self):
        if not self.need("trusted_startup_failure_infra"):
            return
        # 找"无 hello/无响应 → infra"的处理
        found = False
        for dp, dn, fn in os.walk(self.task / "tests"):
            for f in fn:
                if not f.endswith(".py"):
                    continue
                c = code_only(os.path.join(dp, f))
                if re.search(r"hello[^\n]{0,60}is None", c) and re.search(r"infra", c, re.I):
                    found = True
        self.add("trusted_startup_failure_infra", found,
                 "已把'无 hello/无响应'判为 infra" if found else "未见'无 hello→infra'分支（可能误判候选 −10）",
                 "tests/evaluate_verify.py")

    def r_parent_env_fault_infra(self):
        if not self.need("parent_env_fault_infra"):
            return
        found = False
        for dp, dn, fn in os.walk(self.task / "tests"):
            for f in fn:
                if not f.endswith(".py"):
                    continue
                c = code_only(os.path.join(dp, f))
                # env.reset / env.step 是否有 try/except 且归 infra
                if re.search(r"env\.reset\(\)", c) and re.search(r"PARENT_ENV_FAULT|parent_env|parent-side.*infra", c, re.I):
                    found = True
        self.add("parent_env_fault_infra", found,
                 "env.reset/step 异常已归 infra" if found else "未见父环境异常归 infra 的显式处理",
                 "tests/evaluate_verify.py")

    def r_snapshot_trusted_io_infra(self):
        if not self.need("snapshot_trusted_io_infra"):
            return
        found = False
        for dp, dn, fn in os.walk(self.task / "tests"):
            for f in fn:
                if not f.endswith(".py"):
                    continue
                c = code_only(os.path.join(dp, f))
                if re.search(r"ENOSPC|EROFS|EDQUOT", c) and re.search(r"trusted_io|snapshot.*infra|_snapshot_fault", c, re.I):
                    found = True
        self.add("snapshot_trusted_io_infra", found,
                 "快照 I/O 错误已归 infra" if found else "未见快照目的端 I/O 错误归 infra 的分类",
                 "tests/evaluate_verify.py")

    def r_infer_bootstrap_api_supported(self):
        if not self.need("infer_bootstrap_api_supported"):
            return
        bad_apis = ["Tensor.is_integral"]  # 已证不存在于 torch 2.2/2.8
        hits = []
        for dp, dn, fn in os.walk(self.task / "tests"):
            for f in fn:
                if not f.endswith(".py"):
                    continue
                c = code_only(os.path.join(dp, f))
                for api in bad_apis:
                    if api in c:
                        hits.append(f"{f}: {api}")
        self.add("infer_bootstrap_api_supported", not hits,
                 "未使用不存在的 torch API" if not hits else f"使用了不存在的 API: {hits}",
                 "tests/infer_candidate.py")

    def r_pipe_drain_no_deadlock(self):
        if not self.need("pipe_drain_no_deadlock"):
            return
        ok = False
        for dp, dn, fn in os.walk(self.task / "tests"):
            for f in fn:
                if not f.endswith(".py"):
                    continue
                c = txt(os.path.join(dp, f))
                # 有 PIPE 就要有并发排空（线程/select）
                if "subprocess.PIPE" in c and re.search(r"threading\.Thread|select\.(select|poll)|communicate\(", c):
                    ok = True
        self.add("pipe_drain_no_deadlock", ok,
                 "PIPE 有并发排空/communicate" if ok else "PIPE 可能未排空（大日志会死锁）",
                 "tests/evaluate_verify.py")

    def r_mixed_dtype_argmax_rowwise(self):
        if not self.need("mixed_dtype_argmax_rowwise"):
            return
        found = False
        for dp, dn, fn in os.walk(self.task / "tests"):
            for f in fn:
                if not f.endswith(".py"):
                    continue
                c = code_text = txt(os.path.join(dp, f))
                if re.search(r"preds_from_original_dtype|original_dtype_argmax|逐行合并|rowwise", c):
                    found = True
        self.add("mixed_dtype_argmax_rowwise", found,
                 "混合 dtype argmax 逐行合并" if found else "未见逐行合并处理（可能整段丢弃整数行）",
                 "tests/*.py")

    def r_int64_argmax_precision(self):
        if not self.need("int64_argmax_precision"):
            return
        found = False
        for dp, dn, fn in os.walk(self.task / "tests"):
            for f in fn:
                if not f.endswith(".py"):
                    continue
                c = txt(os.path.join(dp, f))
                if re.search(r"original_dtype|_ORIGINAL_DTYPE_ARGMAX|argmax.*dtype.*原始", c):
                    found = True
        self.add("int64_argmax_precision", found,
                 "原始 dtype argmax 后再转 float64" if found else "未见 int64 精度保护",
                 "tests/infer_candidate.py")

    # ---- 5. 依赖锁 ----
    def r_dependency_lock(self):
        if not self.need("dependency_lock"):
            return
        results = []
        for ctx in ("environment", "tests"):
            d = self.task / ctx
            if not d.is_dir():
                continue
            req = txt(d / "requirements.txt")
            con = txt(d / "constraints.txt")
            df = txt(d / "Dockerfile")
            # 逐行解析钉版
            pins, unpinned = [], []
            for l in req.split("\n"):
                l = l.split("#")[0].strip()
                if not l or l.startswith("-"):
                    continue
                m = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)\s*==\s*(\S+)", l)
                if m:
                    pins.append((m.group(1), m.group(2)))
                else:
                    m2 = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)", l)
                    if m2:
                        unpinned.append(m2.group(1))
            results.append(f"{ctx}: pins={len(pins)} unpinned={unpinned[:3]}")
            if unpinned:
                self.add("dependency_lock", False, f"{ctx} 有未钉版依赖 {unpinned[:5]}", str(d / "requirements.txt"))
                return
            # constraints 消费 + 一致性
            if con:
                if "-c" not in df or "constraints" not in df:
                    self.add("dependency_lock", False, f"{ctx}: 有 constraints 但 Dockerfile 未消费", str(d / "Dockerfile"))
                    return
                cpin = {}
                for l in con.split("\n"):
                    l = l.split("#")[0].strip()
                    m = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)\s*==\s*(\S+)", l)
                    if m:
                        cpin[re.sub(r"[-_.]+", "-", m.group(1)).lower()] = m.group(2)
                conflicts = [(n, v, cpin[re.sub(r"[-_.]+", "-", n).lower()])
                             for n, v in pins
                             if re.sub(r"[-_.]+", "-", n).lower() in cpin
                             and cpin[re.sub(r"[-_.]+", "-", n).lower()] != v]
                if conflicts:
                    self.add("dependency_lock", False,
                             f"{ctx}: requirements/constraints 冲突 {conflicts[:3]}", str(d / "constraints.txt"))
                    return
            else:
                # 某侧无 constraints 时：若全部依赖已 == 直钉，视为可接受（0823 型，平台已 PASS）
                if pins and not unpinned:
                    results.append(f"{ctx}: pins={len(pins)} 全钉（无 constraints，可接受）")
                    continue
                self.add("dependency_lock", False, f"{ctx}: 无 constraints.txt 且有未钉版", str(d))
                return
        self.add("dependency_lock", True, f"两侧依赖锁完整: {'; '.join(results)}", "environment/ tests/")

    def r_apt_offline_or_pinned(self):
        if not self.need("apt_offline_or_pinned"):
            return
        for ctx in ("environment", "tests"):
            df_p = self.task / ctx / "Dockerfile"
            if not df_p.exists():
                continue
            df = txt(df_p)
            code = "\n".join(l.split("#")[0] for l in df.split("\n"))
            if "snapshot.ubuntu.com" in code:
                self.add("apt_offline_or_pinned", False, f"{ctx}: 用 ubuntu 时间快照（禁止）", str(df_p))
                return
            if "file:///tmp/debs" in code or "file:///debs" in code:
                # 离线模式 → 检查索引存在
                if not (self.task / ctx / "debs" / "Packages").exists():
                    self.add("apt_offline_or_pinned", False, f"{ctx}: 用离线源但缺 debs/Packages", str(df_p))
                    return
            elif "archive.ubuntu.com" in code:
                # 需钉全版本
                m = re.search(r"apt-get install[^&]*--no-install-recommends(.*?)(?:\n\s*&&|\n\n)", code, re.S)
                if m:
                    bare = re.findall(r"(?:^|\s)([a-z][a-z0-9.+-]*)(?=\s|\\|$)", m.group(1))
                    ub = [b for b in bare if b not in ("install", "apt-get", "y", "no-install-recommends")]
                    if ub:
                        self.add("apt_offline_or_pinned", False,
                                 f"{ctx}: archive 源但未钉版包 {ub[:5]}", str(df_p))
                        return
        self.add("apt_offline_or_pinned", True, "apt 侧无时间快照、版本已钉或离线化", "Dockerfiles")

    def r_offline_deb_manifest_consistent(self):
        if not self.need("offline_deb_manifest_consistent"):
            return
        for ctx in ("environment", "tests"):
            debs = self.task / ctx / "debs"
            if not debs.is_dir():
                continue
            pkgf = debs / "Packages"
            if not pkgf.exists():
                self.add("offline_deb_manifest_consistent", False, f"{ctx}: debs 存在但缺 Packages", str(debs))
                return
            idx = {}
            cur = None
            for line in txt(pkgf).split("\n"):
                if line.startswith("Package: "):
                    cur = line[9:].strip()
                elif line.startswith("Version: ") and cur:
                    idx[cur] = line[9:].strip()
            # Dockerfile 钉版 vs 索引
            df = txt(self.task / ctx / "Dockerfile")
            m = re.search(r"apt-get install[^&]*--no-install-recommends(.*?)(?:\n\s*&&|\n\n)", df, re.S)
            if m:
                mism = [(n, v, idx[n]) for n, v in re.findall(r"([a-z][a-z0-9.+-]*)=([^\s\\]+)", m.group(1))
                        if n in idx and idx[n] != v]
                if mism:
                    self.add("offline_deb_manifest_consistent", False,
                             f"{ctx}: Dockerfile 与索引不一致 {mism[:3]}", str(pkgf))
                    return
        self.add("offline_deb_manifest_consistent", True, "离线索引与 Dockerfile 钉版一致", "debs/")

    def r_base_image_digest_pinned(self):
        if not self.need("base_image_digest_pinned"):
            return
        bad = []
        for ctx in ("environment", "tests"):
            df = txt(self.task / ctx / "Dockerfile")
            for m in re.finditer(r"^FROM\s+(\S+)", df, re.M):
                ref = m.group(1)
                if "@sha256:" not in ref:
                    bad.append(f"{ctx}: {ref}")
        self.add("base_image_digest_pinned", not bad,
                 "全部 FROM 钉了 digest" if not bad else f"未钉 digest: {bad[:3]}",
                 "Dockerfiles")

    # ---- 6. 资源声明 ----
    def r_resource_disk_declared(self):
        if not self.need("resource_disk_declared"):
            return
        t = txt(self.task / "task.toml")
        miss = []
        for sec in ("[environment]", "[verifier.environment]"):
            # 用「下一个表头」的精确边界（[xxx] 独占一行）
            m = re.search(rf"^{re.escape(sec)}\s*$", t, re.M)
            if not m:
                miss.append(f"{sec} 缺失")
                continue
            rest = t[m.end():]
            nm = re.search(r"^\[[A-Za-z0-9_.]+\]\s*$", rest, re.M)
            block = rest[:nm.start()] if nm else rest
            bcode = "\n".join(l.split("#")[0] for l in block.split("\n"))
            for k in ("cpus", "memory_mb", "storage_mb"):
                if not re.search(rf"^{k}\s*=", bcode, re.M):
                    miss.append(f"{sec}.{k}")
        self.add("resource_disk_declared", not miss,
                 "两侧资源声明完整（含 storage_mb）" if not miss else f"缺: {miss}",
                 "task.toml")

    def r_resource_instruction_mirrors(self):
        if not self.need("resource_instruction_mirrors"):
            return
        instr = txt(self.task / "instruction.md")
        found = bool(re.search(r"磁盘|disk|storage|GiB|GB", instr)) and bool(re.search(r"存储|容量|上限", instr))
        self.add("resource_instruction_mirrors", found,
                 "题面有资源/磁盘合同段" if found else "题面无磁盘容量说明",
                 "instruction.md")

    # ---- 7. 题面-实现容量口径 ----
    def r_source_size_contract_aligned(self):
        if not self.need("source_size_contract_aligned"):
            return
        instr = txt(self.task / "instruction.md")
        py = ""
        for dp, dn, fn in os.walk(self.task):
            for f in fn:
                if f.endswith(".py") and "test" in dp:
                    py += code_only(os.path.join(dp, f))
        # 题面声明的字符上限
        chars = [int(x.replace(",", "")) for x in re.findall(r"([\d,]{4,})\s*(?:个)?字符", instr)]
        # 代码里的字符/字节常量
        char_consts = {n: v.replace("_", "").replace(" ", "")
                       for n, v in re.findall(r"(MAX_[A-Z_]*CHARS?)\s*=\s*([\d_ *]+)", py)}
        self.add("source_size_contract_aligned", True,
                 f"题面字符上限={chars[:2]} 代码字符常量={list(char_consts.items())[:2]}"
                 f"（需人工确认同口径；若代码用字节拒绝则必判不一致）",
                 "instruction.md; tests/*.py", blocking=False, status="manual")

    def r_ckpt_size_contract_aligned(self):
        if not self.need("ckpt_size_contract_aligned"):
            return
        instr = txt(self.task / "instruction.md")
        disclosed = bool(re.search(r"4\s*GiB|4GiB|4\s*×\s*1024", instr))
        has_const = False
        for dp, dn, fn in os.walk(self.task / "tests"):
            for f in fn:
                if f.endswith(".py") and re.search(r"_MAX_CKPT_BYTES|MAX_CKPT", txt(os.path.join(dp, f))):
                    has_const = True
        if has_const and not disclosed:
            self.add("ckpt_size_contract_aligned", False,
                     "代码有单权重 4GiB 上限但题面未公开", "instruction.md vs tests/")
        else:
            self.add("ckpt_size_contract_aligned", True,
                     "单权重上限已公开或无该限制" if disclosed else "无单权重上限", "")

    # ---- 8. G03 ----
    def r_g03_role_source_binding_protocol(self):
        if not self.need("g03_role_source_binding_protocol"):
            return
        # 0340 型：protocol_binding.json
        pb = self.root / "optimization_evidence" / "protocol_binding.json"
        # 2001/0823 型：reference_runs + baseline_runs
        runs = (self.root / "optimization_evidence" / "reference_runs").is_dir()
        # 2768 型：calibration.json
        cal = (self.task / "tests" / "calibration.json").exists()
        found = pb.exists() or runs or cal
        self.add("g03_role_source_binding_protocol", found,
                 "G03 证据存在（protocol_binding / reference_runs / calibration）" if found
                 else "未找到 G03 校准证据",
                 f"protocol_binding={pb.exists()} reference_runs={runs} calibration={cal}")
        # 记录兼容前置条件
        if pb.exists():
            b = jload(pb)
            if b.get("known_gaps") or b.get("not_claimed"):
                self.add("g03_protocol_change_waiver_check", True,
                         "protocol_binding 已登记 known_gaps/not_claimed（记录兼容前置条件）", str(pb),
                         blocking=False, status="manual")

    # ---- 9. Oracle ----
    def r_oracle_handoff_source_before_training(self):
        if not self.need("oracle_handoff_source_before_training"):
            return
        solve = self.task / "solution" / "solve.sh"
        if not solve.exists():
            self.add("oracle_handoff_source_before_training", True, "无 solve.sh（可能用其他入口）", "",
                     blocking=False, status="manual")
            return
        s = code_only(solve, is_path=True)
        # 反模式：rm -rf OUT 之后不 mkdir OUT
        bad = re.search(r"rm\s+-rf\s+[\"']?\$?\w*OUT\w*[\"']?", s) and not re.search(r"mkdir\s+-p\s+[\"']?\$?\w*OUT", s)
        self.add("oracle_handoff_source_before_training", not bad,
                 "solve.sh 未删输出目录后不重建" if not bad else "solve.sh 删 OUT 后未 mkdir -p OUT（cp 会失败）",
                 str(solve))

    # ---- 10. 采用方法的 provenance ----
    def r_adopted_method_provenance(self):
        if not self.need("adopted_method_provenance"):
            return
        bm = self.root / "expert_evidence" / "best_method"
        if not bm.is_dir():
            self.add("adopted_method_provenance", True, "无 best_method 目录", "",
                     blocking=False, status="manual")
            return
        # 检查 train.py / run.sh 是否产出 provenance.json
        ok = False
        for f in ("train.py", "run.sh"):
            p = bm / f
            if p.exists() and re.search(r"provenance\.json", txt(p)):
                ok = True
        self.add("adopted_method_provenance", ok,
                 "best_method 产出 provenance.json" if ok else "best_method 未产出 provenance.json（复现会 FORMAT_ERROR）",
                 str(bm))

    # ---- 跑全部 ----
    def run(self):
        methods = [
            self.r_canonical_task_toml, self.r_no_expert_docker_image,
            self.r_single_formal_reward, self.r_no_reward_txt_publish,
            self.r_nop_reward_authority_declared,
            self.r_hard_gate_minus_10, self.r_trusted_fault_no_score,
            self.r_trusted_fault_infra_marked, self.r_trusted_startup_failure_infra,
            self.r_parent_env_fault_infra, self.r_snapshot_trusted_io_infra,
            self.r_infer_bootstrap_api_supported, self.r_pipe_drain_no_deadlock,
            self.r_mixed_dtype_argmax_rowwise, self.r_int64_argmax_precision,
            self.r_dependency_lock, self.r_apt_offline_or_pinned,
            self.r_offline_deb_manifest_consistent, self.r_base_image_digest_pinned,
            self.r_resource_disk_declared, self.r_resource_instruction_mirrors,
            self.r_source_size_contract_aligned, self.r_ckpt_size_contract_aligned,
            self.r_g03_role_source_binding_protocol,
            self.r_oracle_handoff_source_before_training,
            self.r_adopted_method_provenance,
        ]
        for m in methods:
            try:
                m()
            except Exception as e:
                self.findings.append({
                    "rule": m.__name__.replace("r_", ""), "status": "manual",
                    "blocking": False, "reason": f"检查异常: {type(e).__name__}: {e}", "evidence": "",
                })
        # 补齐 profile 声明但未实现的规则 → skipped
        implemented = {f["rule"] for f in self.findings}
        for r in sorted(self.applicable):
            if r not in implemented:
                self.findings.append({
                    "rule": r, "status": "skipped", "blocking": False,
                    "reason": "规则已在 profile 声明但 v3.0 尚未实现检查", "evidence": "",
                })
        return self.findings


def detect_profile(root: Path) -> str:
    """按 detect_markers 自动识别 profile。

    marker 用**文件名**而非固定相对路径匹配（前缀 ! 表示按文件名）：
    各题的目录深度不一（0340 是包根、2768 是 workspace/harbor_task），
    用固定相对路径会识别失败并错误落到 default profile。
    识别只是省事，审阅者始终可用 --profile 覆盖。
    """
    best, best_score = "default", 0
    for pf in PROFILES.glob("*.json"):
        if pf.name.startswith("_"):
            continue
        d = jload(pf)
        markers = d.get("detect_markers") or {}
        score = 0
        for m in markers:
            if m.startswith("!"):
                # !name → 全树按文件名匹配，忽略目录深度
                target = Path(m[1:]).name
                if any(p.name == target for p in root.rglob(target)):
                    score += 1
            elif (root / m).exists():
                score += 1
        if score > best_score:
            best, best_score = d.get("profile", pf.stem), score
    return best


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True)
    ap.add_argument("--profile", default=None)
    ap.add_argument("--auto-profile", action="store_true")
    ap.add_argument("--out", default=None)
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    root = Path(args.root)
    if not root.is_dir():
        print(f"目录不存在: {root}")
        return 2

    pname = args.profile
    if not pname:
        pname = detect_profile(root) if args.auto_profile else "default"
    pf_path = PROFILES / f"{pname}.json"
    if not pf_path.exists():
        print(f"profile 不存在: {pname}（可用: {[p.stem for p in PROFILES.glob('*.json')]}）")
        return 2
    profile = jload(pf_path)

    g = Gate(root, profile)
    findings = g.run()

    counts = {"pass": 0, "fail": 0, "skipped": 0, "manual": 0}
    for f in findings:
        counts[f["status"]] = counts.get(f["status"], 0) + 1

    # 注意：本脚本只产线索，不产结论。
    #   "fail" 表示「机械规则未通过」，必须回到源码人工确认后才是 finding。
    #   "pass" 不代表该规则在语义上成立，只代表没扫出可疑点。
    #   结论由审阅者按 SKILL.md 五要素出，不由本脚本出。
    leads = [f for f in findings if f["status"] in ("fail", "manual")]

    result = {
        "schema": "aeqa-leads/3.1",
        "root": str(root),
        "profile": profile.get("profile"),
        "note": "机械线索扫描，不构成质检结论。每条 lead 须回源码确认。",
        "counts": counts,
        "leads": leads,
        "all_checks": findings,
    }
    if args.out:
        Path(args.out).write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"=== aeqa 线索扫描 | profile={profile.get('profile')} | 不构成结论 ===")
    print(f"线索={counts['fail']} 待人工={counts['manual']} 未命中={counts['pass']} 不适用={counts['skipped']}\n")
    for f in findings:
        if f["status"] == "pass" and not args.verbose:
            continue
        icon = {"pass": "·", "fail": "!", "manual": "?", "skipped": "-"}[f["status"]]
        print(f"  {icon} [{f['rule']}] {f['reason'][:160]}")
    if leads:
        print(f"\n以上 {len(leads)} 条为待确认线索：请按 SKILL.md 逐条回源码，")
        print("补 file:line + trigger + impact + remediation + responsibility 后才写成 finding。")
    return 0


if __name__ == "__main__":
    sys.exit(main())