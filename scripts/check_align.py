#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""内场对齐校验器：检查 finding 能否直接投进 0.5.6 报告结构。

只做格式校验，不判断内容对错。分两级：
  FAIL  = 内场必有字段缺失或取值越界（100% 的样本都满足）
  WARN  = 风格建议（样本覆盖率低，不影响可投递）

校准依据：25 份真实报告共 337 条 finding。
  必填 100%: rule/check_id/level/blocking/evidence/reason/remediation/requirement_source
  可选: code 32%（0.5.6 新增）/ responsibility 6%

用法：python3 -I scripts/check_align.py findings.json
"""
import json
import re
import sys

RULES = {
    "reward_protocol", "task_contract", "reference_calibration", "runtime_failure",
    "oracle", "hard_gate", "dependency_lock", "artifact_binding", "resource_limit",
    "public_dev", "private_boundary", "third_party_source", "data_assets",
}
LEVELS = {"L0", "L1", "L2", "scope"}
SOURCES = {"current_standard", "project_continuation"}
RESPONSIBILITY = {"author", "platform", "coordination"}
REQUIRED = ["rule", "check_id", "level", "blocking",
            "evidence", "reason", "remediation", "requirement_source"]
OFFICIAL_CHECK_IDS = {
    "G01", "G02", "G03",
    *(f"QA{i:02d}" for i in range(1, 22)),
    "H01", "H02", "H03", "H04", "H05",
    "T01", "T02",
    *(f"F{i:02d}" for i in range(1, 8)),
    "CS03", "CS04", "CS05",
    *(f"A{i:02d}" for i in range(1, 7)),
    "B-C01", "B-C02", "B-C03", "B-C04",
    *(f"B-P{i:02d}" for i in range(1, 26)),
    *(f"B-E{i:02d}" for i in range(1, 10)),
    "B-GPU", "B-ENV",
    "B-S01", "B-S02", "B-S03",
}
CODE_PREFIX = RULES | {"current", "delivery", "historical", "contract", "g03"}
TASK_ID_PREFIX_RE = re.compile(r"^(auto|autore)[a-z0-9_-]*\d+$", re.IGNORECASE)
# 内场合法的定位语法（宽松：能定位即可，不强制行号）
#   path:12        单行
#   path:2-10      行范围
#   path#L12-L17   行范围（GitHub 风格）
#   path#/a/b/c    JSON Pointer
ANCHOR = re.compile(r"(:\d+|#L\d+|#/)")


def _valid_code_prefix(prefix: str) -> bool:
    return prefix in CODE_PREFIX or bool(TASK_ID_PREFIX_RE.match(prefix))


def check(f):
    errs, warns = [], []
    for k in REQUIRED:
        if k not in f:
            errs.append(f"缺必有字段 {k}")
    if f.get("rule") not in RULES:
        errs.append(f"rule {f.get('rule')!r} 不在 13 词表")
    if f.get("check_id") not in OFFICIAL_CHECK_IDS:
        errs.append(f"check_id {f.get('check_id')!r} 不在官方 90 项编号词表内（注意无 CS01/CS02）")
    if f.get("level") not in LEVELS:
        errs.append(f"level {f.get('level')!r} 不在 {{L0,L1,L2,scope}}")
    if f.get("requirement_source") not in SOURCES:
        errs.append(f"requirement_source {f.get('requirement_source')!r} 只允许 "
                    "current_standard / project_continuation")
    if not isinstance(f.get("blocking"), bool):
        errs.append("blocking 必须是布尔值")
    elif f.get("level") == "L0" and f.get("blocking") is not True:
        errs.append("level=='L0' 时 blocking 必须为 true")
    ev = f.get("evidence")
    if not isinstance(ev, list):
        errs.append("evidence 必须是数组")
    elif not ev:
        errs.append("evidence 为空")
    elif not all(isinstance(e, str) and ANCHOR.search(e) for e in ev):
        errs.append("evidence 每项须是字符串且带定位符（path:12 / path:2-10 / path#L12-L17 / path#/json/ptr）")

    # 以下为可选/风格
    code = f.get("code")
    if code is not None:
        if not (isinstance(code, str) and 2 <= code.count(".") + 1 and _valid_code_prefix(code.split(".")[0])):
            errs.append(f"code {code!r} 语法不符（<域>.<缺陷型>，域须为 13 rule / current / historical / contract / delivery / g03 / 题号前缀）")
    else:
        warns.append("无 code（0.5.6+ 建议补；32% 样本有）")
    if "responsibility" in f and f["responsibility"] not in RESPONSIBILITY:
        errs.append(f"responsibility {f['responsibility']!r} 不在 {RESPONSIBILITY}")
    if len(f.get("reason", "")) < 80:
        warns.append("reason 偏短（建议位置+触发+影响三段）")
    if not any(k in f.get("reason", "") for k in ("不声称本机已发生", "静态可达", "不因此", "不据此", "不预测")):
        warns.append("reason 无显式可达性声明（11% 样本有，属风格）")
    if not any(k in f.get("remediation", "") for k in ("无需改", "不需要改", "不改")):
        warns.append("remediation 无「无需改 …」边界声明（5% 样本有，属风格）")
    return errs, warns


def main():
    path = sys.argv[1]
    d = json.load(open(path, encoding="utf-8"))
    fs = d.get("findings", d if isinstance(d, list) else [])
    nerr = nwarn = 0
    for i, f in enumerate(fs, 1):
        errs, warns = check(f)
        nerr += len(errs); nwarn += len(warns)
        if errs:
            print(f"[FAIL] #{i} {f.get('rule')} / {f.get('code')} / {f.get('check_id')} / {f.get('level')}")
            for e in errs:
                print(f"        - {e}")
        elif warns and len(sys.argv) > 2:
            print(f"[WARN] #{i} {f.get('rule')} / {f.get('check_id')}")
            for w in warns:
                print(f"        - {w}")
    print(f"\n{len(fs)} 条 finding | FAIL {nerr} 项 | WARN {nwarn} 项")
    print("FAIL=0 即可投递" if nerr == 0 else "存在不可投递项")
    return 0 if nerr == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
