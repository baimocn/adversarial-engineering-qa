#!/usr/bin/env python3
"""
tests/evaluate_verify.py —— Verifier 可信评分进程

流程（在 Hidden 数据集上）：
  1. 用候选代码跑官方 train.py（多个 seed），产出策略
  2. **由本进程自己** 建环境、跑评测回合、统计 episode_success
     —— 不读候选的任何自报结果文件
  3. 按 Baseline / Reference 锚点归一化，写 reward.json（仅有限数值指标，
     QA06/H04）与 reward_detail.json（完整诊断）

★ 与 candidate 的隔离：
  - 本脚本只把候选当「黑盒命令」执行，不 import 候选的 eval 代码
  - 评测用的 env 由本脚本自建（import 官方 envs，不是候选可能被改的副本）
  - 权重由候选产出，但评测由本进程执行
  - 候选训练 subprocess 以非 root 用户运行（QA10/H03 降权），
    与 /tests 下可信评分文件（root 属主、已 chmod a-w）权限隔离
"""
import argparse
import errno
import hmac
import json
import math
import os
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import types

VERIFIER_ONLY = os.path.dirname(os.path.abspath(__file__))
# ★ 可信环境副本：Verifier 镜像自带**未经候选修改**的 envs/ 与 config.yaml。
#   —— 只锁 envs（环境定义与奖励函数）与 config.yaml，不锁模型/损失代码：
#   候选被允许改tdmpc2.py / iq.py / common/（那正是本题优化面），
#   若这里也用官方副本，候选的优化会被整体作废，永远测不出差异。
TRUSTED_ENV_DIR = os.path.join(VERIFIER_ONLY, "trusted_env")


# ★★ v25.5.10（第 7 轮，N1/F3 critical 修复）：**guard 通道不再向候选进程下发任何秘密**。
#
#   第 6 轮的做法（固定高 fd 198 + 随机 nonce 经 `VERIFIER_GUARD_NONCE` 环境变量
#   下发）在第 6 轮 QA 被判 critical：guard_only 子进程会 import 候选模块，而
#   **模块级代码可以直接读 os.environ 取得 nonce**，于是在真实 verdict 之前抢先
#   写出一条带正确 nonce 的 `{"guard":"ok"}`，父进程采信即把真实的
#   `frozen_method_tampered` 洗白。
#
#   结构性事实（本轮据此重排架构，而不是换一个更隐蔽的信道）：
#     **只要秘密与候选代码同处一个进程，候选就能读到它** —— env / argv / fd /
#     /proc/self/environ 都是同一进程可读的。任何"在候选进程里产生判据、再用
#     秘密认证该判据"的方案都不可信。
#
#   本轮的三条结构改动：
#     ① **权威判据搬到父进程**（`parent_frozen_verdict`）：父进程读候选源码的
#        一份**只读快照**（候选写不到）→ `compile()`（只编译，**不执行**）→
#        取 class TDMPC2 三个冻结方法的**代码对象指纹**与可信副本逐位比对；
#        另做类头/派发钩子/模块级重绑定的 AST 检查。父进程**从不 import 候选**，
#        因此这条判据不受候选进程内任何改写影响（候选改 `__main__._frozen_guard_reason`
#        也改不到父进程）。
#     ② **guard_only 子进程降级为 record_only 自检**：它仍然 import 候选并跑与
#        评测子进程相同的 `_frozen_guard_reason()`，但其输出**只写日志留痕**，
#        不参与 ok/tampered 判定；它也不再接收任何 nonce。这样即使候选在子进程里
#        伪造/静默自检，也只能改变"留痕内容"，改变不了父进程的判定。
#     ③ **协议 fd 号只经 argv 传递**（`--proto_fd`），且明确**不是秘密** ——
#        它只用于避免与候选的 stdout/日志混流；高位数只为降低盲扫误撞概率。
#   ⚠️ 与 policy_server 的关系：policy 通道的动作绑定见 policy_server 的
#      request_id 协议（N2，v25.5.10）；两者共用"候选进程内的一切都不可信"这条前提。
GUARD_PROTO_FD = 198
POLICY_PROTO_FD = 197
# 父进程侧冻结面校验的源码上限。
#
# ★ v34（2026-11-29 返修 QA11）：与 instruction.md 公开合同对齐。
#   旧版此处是 1024*1024 且被两种口径混用：
#     · _parse_bounded() 对 len(src)（已是 utf-8-sig 解码后的**字符数**）比较；
#     · parent_frozen_verdict() 对 os.path.getsize()（**字节数**）比较。
#   同一个常量两种语义 ⇒ 同样是 1.1MiB 纯 ASCII 注释文件，两处结果可能不一致，
#   且都比题面公布的「1,600,000 解码后字符」更紧（题面明文声明"不存在公开允许、
#   门禁另算的额外隐藏上限"）。本轮改为：
#     · MAX_FROZEN_SOURCE_CHARS —— 权威判据，与 hard_gate.MAX_AST_SOURCE_BYTES
#       和题面同口径，都是「UTF-8 解码（剥 BOM）后的字符数」，值同为 1,600,000；
#     · MAX_FROZEN_SOURCE_BYTES —— 仅作防御性字节闸门（防 4 字节 UTF-8 撑爆
#       内存），设为 4 倍字符上限，正常提交永远不会先撞它。
#   权威判据仍是 parse 后的节点数（MAX_FROZEN_AST_NODES）与 walk 预算；
#   放宽字符上限不会放开 DoS —— 200,000 节点预算才是实际瓶颈（诚实 tdmpc2.py
#   仅 4,383 节点，留 45× 余量）。
MAX_FROZEN_SOURCE_CHARS = 1_600_000
MAX_FROZEN_SOURCE_BYTES = 4 * MAX_FROZEN_SOURCE_CHARS
# ★ v25.5.10（R2-B5）：所有 ast.parse / ast.walk 站点统一走带预算的入口
#   （与 hard_gate.parse_checked 同口径）。候选可把超大/深嵌套源码当载荷，
#   裸 parse/walk 会把评分进程拖死或炸成非预期退出码。
MAX_FROZEN_AST_NODES = 200000


class FrozenAstBudgetExceeded(RuntimeError):
    """冻结面源码在预算内无法解析/遍历（⇒ 候选侧不可验证）。"""


def _parse_bounded(src, path="<frozen-source>"):
    """带字符/节点/递归预算的 ast.parse（与 hard_gate.parse_checked 同口径）。

    ★ v34：预算判据改为「解码后字符数」MAX_FROZEN_SOURCE_CHARS，与
      instruction.md 公布口径一致。src 已是解码后的 str，len() 即字符数。
    """
    import ast

    if src is not None and len(src) > MAX_FROZEN_SOURCE_CHARS:
        raise FrozenAstBudgetExceeded(
            "source size %d chars exceeds %d chars"
            % (len(src), MAX_FROZEN_SOURCE_CHARS))
    try:
        tree = ast.parse(src)
    except (RecursionError, MemoryError) as exc:
        raise FrozenAstBudgetExceeded("parser limit hit: %s" % type(exc).__name__)
    n = 0
    stack = [tree]
    while stack:
        node = stack.pop()
        n += 1
        if n > MAX_FROZEN_AST_NODES:
            raise FrozenAstBudgetExceeded(
                "AST node count exceeds %d" % MAX_FROZEN_AST_NODES)
        stack.extend(ast.iter_child_nodes(node))
    return tree


def _walk_bounded(tree):
    """带节点预算的迭代式 ast.walk（不递归，防深树 RecursionError）。"""
    import ast

    n = 0
    stack = [tree]
    while stack:
        node = stack.pop()
        n += 1
        if n > MAX_FROZEN_AST_NODES:
            raise FrozenAstBudgetExceeded(
                "AST walk exceeds %d nodes" % MAX_FROZEN_AST_NODES)
        stack.extend(ast.iter_child_nodes(node))
        yield node


def _new_request_id():
    """一次性 request id：随机、不可预测，用于把响应绑定到具体请求（N2）。

    注意：它**不是**"候选读不到的秘密"——候选与协议循环同进程，理论上能读到
    自己收到的请求帧。这里的安全性质是**绑定**（父进程只接受与当前请求
    request_id 相同且唯一的那条响应），不是"不可伪造的认证"。
    与第 6 轮失败的 guard nonce 的差别：这里**不声称**它能认证一个执行候选代码
    的进程；权威判据不依赖这个通道（见 `parent_frozen_verdict`）。
    """
    return secrets.token_hex(16)


# ★ 2026-10-24 新增（QA05）：评测协议可信骨架。build_eval_cfg 以此为基座，
#   候选只能覆盖其中的 method_keys_allowed 白名单键。
PROTOCOL_CONFIG_PATH = os.path.join(VERIFIER_ONLY, "protocol_config.yaml")

# ★★★ 2026-10-26 新增（官方三次质检 QA11）：**锚点口径的评测协议，硬锁定**。
#
#   归一化 score=(x−B)/(U−B) 只有在 x 与 B/R 同口径时才有意义，故这里把
#   单次评分要跑多少步、跑哪些 seed 写死，不再让 submission.json 决定。
#
#   ▸ PROTOCOL_STEPS = 15000
#       与 task.toml 的 max_timesteps=15000、锚点实测步数一致。
#
#   ▸ PROTOCOL_SEEDS = (1,)
#       ★ 单次验证 1 个 seed，与 task.toml 的 runs_per_verification = 1 一致。
#       为什么不是 3：time_limit_seconds=7200 是**单次出分**硬上限，
#       而 30 回合评测固定占约 1700–2185s，reference 单 seed 训练最坏 4006.8s
#       ⇒ 1 seed 合计最坏 5837.9s（train 4006.8 + eval 1831.1，12 份 15k 正式 run
#       实测上界，含 Public 臂）装得进 7200s；3 seed 需 3×5837.9=17513.7s，必然超限。
#       ★ 2026-10-29 订正：旧文本写「训练最坏 5289s ⇒ 1 seed 约 5838s」，5289s 是
#       v13 已作废的旧基准（比实测乐观 9.3%），5838s 亦非真实上界。上界以
#       optimization_evidence/ 12 份 15k 正式 run 复算结果 5837.9s 为准，
#       与 task.toml 的 [scoring.qa15_declaration] 一致。
#       ★ 本段为注释，不参与任何评分逻辑；被代码读取的 PROTOCOL_STEPS/PROTOCOL_SEEDS 未变。
#       ★ 锚点侧仍是 **3 seed 离线实测**（seed 1/2/3），σ_B 由那 3 个值算出，
#         不因单次验证取 1 seed 而失去统计意义。
#       ★ 因此"单次出分只测 seed 1"不等于"只信 seed 1"：裁判尺子（B/R/σ_B）
#         建立在 3 seed 上，被测对象单次只在 seed 1 上量一次。
#
#   候选在 submission.json 里写的 steps/seeds **不参与决定协议**，
#   只作为声明记入 reward_detail.json 的 degradations 供审计比对。
#   评测方仍可用 CLI --steps/--seeds 显式覆盖（NOP 冒烟 / 本地调试用），
#   一旦覆盖会落 evaluator_protocol_override 并标注 score_effect=not_comparable。
PROTOCOL_STEPS = 15000
PROTOCOL_SEEDS = (1,)

# 最近一次 build_eval_cfg 的方法面审计信息（写入 reward_detail.json）
_LAST_METHOD_CONFIG = {}


def log(msg):
    print("[verify] %s" % msg, flush=True)


def atomic_write_json(path, obj):
    """★ QA09 原子写入：先在同目录写唯一临时文件，fsync 后用 os.replace 原子替换。

    为什么必须这样做（而不是 open(path,'w') 直写）：
      reward.json 是 Harness 读取的评分产物。直写时若进程在写一半被杀
      （OOM / 超时 / 断电），磁盘上会留下**截断的半截 JSON** ⇒ Harness 读到
      解析失败，把「候选失败」误判成「基础设施失败」，甚至读到上一次的陈旧分数。
      os.replace 在同文件系统内是原子的：读方要么看到旧文件、要么看到完整新文件，
      永远不会看到半截。临时文件写在目标同目录（不是 /tmp），保证同一文件系统。
    """
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".tmp_", suffix=".json", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, indent=2, ensure_ascii=False)
            f.write("\n")          # ★ 补尾换行，防下游拼接粘连
            f.flush()
            os.fsync(f.fileno())   # ★ 落盘后才 replace，防掉电丢内容
        os.replace(tmp, path)      # ★ 原子替换
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_write_text(path, text):
    """★ QA09 原子写入（纯文本）。语义同 atomic_write_json。"""
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".tmp_", suffix=".txt", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ★★ 2026-11-07（v0.5.0 P0-C/P0-D）：候选违约的统一罚分出口。
#   所有「明确由候选触发的约束拒绝」——冻结面/评分产物篡改（G1–G6 与
#   solution_tampered 收据差异）、快照不一致、评测期改写、动作通道违规、
#   训练后无可评测权重等——一律固定 reward = −10 + 可执行诊断，exit 0。
#   绝不允许走「全部 seed 失败 ⇒ 基础设施错误 ⇒ 不写 reward」的无分路径：
#   原实现中训练期收据差异只 errors.append+continue，单 seed 协议下 per_seed
#   为空 ⇒ all_seeds_failed ⇒ return 6 ⇒ test.sh 按基础设施退出不写 reward，
#   候选改写自己代码反而逃避硬边界罚分（二轮质检 shard-0004 实测缺口）。
#   反向约束：可信故障（锚点缺失/非法、环境崩溃、依赖故障、门禁自身异常）
#   仍走 fail-closed 无分退出，不得伪装成候选 0 分或 −10。
#   reward.json 只放有限数值主分（Harbor 合同）；fault/stage/diff/remediation
#   等诊断一律进 reward_detail.json。
GATE_PENALTY = -10.0


def write_candidate_violation(out_path, detail_path, reason, **extra):
    """把一次候选违约落盘为固定 −10 正式分 + 可执行诊断，返回无异常。"""
    detail = {"reward": GATE_PENALTY, "fault": "candidate", "reason": reason}
    detail.update(extra)
    # ★ 2026-11-26 返修（H04/QA06/QA09/F03/F07）：先写诊断，最后写 reward。
    #   诊断失败时 reward 尚未创建；defer 模式下 out_path 是 pending，
    #   仍由 test.sh 在校验通过后才发布为正式 reward.json。
    atomic_write_json(detail_path, detail)
    atomic_write_json(out_path, {"reward": GATE_PENALTY})
    log("FATAL: 候选违约 ⇒ reward=%s（%s）；诊断与修复建议见 %s"
        % (GATE_PENALTY, reason, detail_path))


def _is_root():
    """当前进程是否 root；非 POSIX（Windows 桩测试）一律按非 root 处理。"""
    try:
        return os.geteuid() == 0
    except AttributeError:
        return False


def _candidate_user():
    """候选训练 subprocess 的降权用户；**root 身份下拿不到即 fail-closed**。

    Verifier 镜像内建非 root 用户 `verifier`（`tests/Dockerfile` 的
    `id verifier || useradd -m -u 1000`）。以该用户跑候选代码 ⇒ 候选写不到
    `/tests` 下的评分器/锚点/可信环境副本（root 属主 + `chmod a-w`）。

    ★ 2026-10-29（v25.1，阻断级口径统一）：原实现「找不到 verifier 就静默退回
      当前用户」。当 Verifier 入口以 root 启动时，这等于**让候选以 root 跑训练**：
      root 不受 `chmod a-w` 约束，可直接改写 `evaluate_verify.py` / `anchors.json` /
      `hidden_expert.dat`，而评测子进程随后会 import 这个文件 ⇒ 整条「评分器可信」
      的前提失效。评测侧 `_candidate_user_strict()` 早已 fail-closed，两侧不一致。
      现统一：非 root 无需降权（返回当前用户，等价）；root 拿不到 verifier 则返回
      None，由 `train_one` 转成 `privilege_drop_unavailable`（基础设施失败、不出分，
      不误判候选 -1）。
    """
    if not _is_root():
        return _current_user()
    try:
        import pwd
        return pwd.getpwnam("verifier").pw_name
    except (KeyError, ImportError):
        log("FATAL: root 身份下镜像内无 verifier 用户 ⇒ fail-closed（拒绝以 root 跑候选训练）")
        return None


def _drop_env(env, run_user):
    """★★★ 2026-10-26 修复（真实镜像 NOP 暴露，阻断级）：
    subprocess.run(user=...) 只做 setuid/setgid，**不重置 HOME**。
    父进程是 root ⇒ os.environ 里 HOME=/root，子进程却以 verifier 身份跑，
      于是 wandb 去写 /root/.cache/wandb/artifacts/tmp ⇒
      PermissionError: [Errno 13] Permission denied: '/root/.cache/wandb/artifacts/tmp'
      ⇒ 训练子进程 rc!=0 ⇒ 全部 seed 失败 ⇒ test.sh 退 6，出不了任何分。

    该缺陷只在「真实 Verifier 镜像 + root 入口」组合下出现：
    之前用派生镜像时我手工在镜像里加了 HOME=/home/verifier 把它盖住了，
    换成 tests/Dockerfile 真实构建的镜像立刻复现。

    正确做法：降权时按目标用户 passwd 记录重定向 HOME 与 XDG 缓存目录，
    并预建可写目录（父进程此时仍是 root）。只覆盖 HOME 相关的键，
    PYTHONPATH / MUJOCO_GL / WANDB_MODE 等仍沿用调用方设置。
    """
    if not run_user:
        return env
    try:
        import pwd
        pw = pwd.getpwnam(run_user)
    except (KeyError, ImportError):
        return env
    home = pw.pw_dir or ("/home/%s" % run_user)
    env["HOME"] = home
    env["USER"] = pw.pw_name
    env["LOGNAME"] = pw.pw_name
    # wandb / matplotlib / 其它库都会用 XDG_CACHE_HOME；不设会退回 $HOME/.cache
    env["XDG_CACHE_HOME"] = os.path.join(home, ".cache")
    # 父进程仍是 root ⇒ 现在就把目录建好并交给目标用户，避免子进程首写失败
    for sub in (".cache", ".cache/wandb", ".config", "wandb"):
        d = os.path.join(home, sub)
        try:
            os.makedirs(d, exist_ok=True)
            os.chown(d, pw.pw_uid, pw.pw_gid)
        except OSError as e:
            log("WARN: 预建 %s 失败（%s），继续" % (d, e))
    try:
        os.chown(home, pw.pw_uid, pw.pw_gid)
    except OSError:
        pass
    return env


# ─────────────────────────────────────────────────────────────────────────────
# ★★ v25.5.10（第 7 轮，F1/F2/N6）：训练失败的**父进程侧可信观测**。
#
#   _observe_resources / _corroborate_resource_failure / _observe_train_failure /
#   _train_failure_is_infra 构成一条「候选不可写」的 infra 归因链：
#     · 候选 train.py 运行在**独立的降权子进程**里，与父进程（Verifier）不共享
#       内存；它能写的只有：自己的 stdout/stderr、自己的退出码、自己工作树文件。
#     · 下面所有观测都在**父进程**完成：Popen 是否抛 OSError/ValueError、
#       communicate 是否 TimeoutExpired、**resource.getrusage(RUSAGE_CHILDREN)**、
#       **cgroup memory.events 的 oom_kill 计数**、**shutil.disk_usage 的磁盘水位**、
#       可选的 **nvidia-smi 显存采样**、waitpid 状态。
#     · _train_failure_is_infra 只读 train_meta 与 rc（父进程亲历的 124 哨兵），
#       **绝不读候选 stdout 文本**。
#
#   ★ 第 6 轮遗留缺陷（本轮修）：
#     · 第 6 轮把 stdout 文本匹配删干净是对的，但注释承诺的
#       `resource.getrusage(RUSAGE_CHILDREN)` / `disk_usage` **一次都没有实现**
#       （grep 0 次调用）—— "真实 OOM 判 infra" 实际只剩「rc<0 就判 resource」，
#       而 rc<0 可以由候选自己 `os.kill(os.getpid(), SIGKILL)` 造出来 ⇒ 逃掉 −10。
#     · 本轮把承诺实现：
#         ① `resource.getrusage(RUSAGE_CHILDREN).ru_maxrss` 真实读取并与
#            cgroup memory.max 对比；
#         ② cgroup `memory.events` 的 `oom_kill` 计数在 spawn 前/后各取一次，
#            **必须观察到增量**才算 OOM；
#         ③ `shutil.disk_usage` 记录磁盘水位；
#         ④ 可选 nvidia-smi 显存采样（无 GPU 时自动跳过，不影响判定）。
#     · **rc<0 不再自动等于 resource**：必须有上述父进程侧佐证之一；无佐证
#       的「被信号终止」默认按候选侧 −10 处理（自造 SIGKILL 不再能洗白）。
#
#   ⚠️ 合规边界：真实超时/真实 OOM 仍判 infra 无分；但"真实"必须由父进程证据
#     支持，而不是由候选的退出码或输出声明。
# ─────────────────────────────────────────────────────────────────────────────
_TRAIN_INFRA_SIGNALS = frozenset(("timeout", "resource", "environment"))
DISK_MIN_FREE_BYTES = 256 * 1024 * 1024
try:                                   # POSIX only; Windows 无 resource 模块
    import resource as _resource
except ImportError:                    # pragma: no cover - Windows 桩测试
    _resource = None


def _cgroup_memory_files():
    """列出当前进程 cgroup 的 memory.events / 上限文件（v2 优先，v1 兜底）。"""
    out = []
    try:
        with open("/proc/self/cgroup", encoding="utf-8", errors="replace") as f:
            txt = f.read()
    except OSError:
        txt = ""
    for line in txt.splitlines():
        parts = line.split(":", 2)
        if len(parts) != 3:
            continue
        _hid, ctrl, rel = parts
        rel = rel.strip().lstrip("/")
        if ctrl == "":                       # cgroup v2
            out.append(os.path.join("/sys/fs/cgroup", rel, "memory.events"))
            out.append(os.path.join("/sys/fs/cgroup", rel, "memory.max"))
        elif "memory" in ctrl.split(","):    # cgroup v1
            out.append(os.path.join("/sys/fs/cgroup/memory", rel, "memory.events"))
            out.append(os.path.join("/sys/fs/cgroup/memory", rel, "memory.oom_control"))
            out.append(os.path.join("/sys/fs/cgroup/memory", rel, "memory.limit_in_bytes"))
    # 容器内常见的根挂载（v2）
    out += ["/sys/fs/cgroup/memory.events", "/sys/fs/cgroup/memory.max"]
    seen, uniq = set(), []
    for p in out:
        if p not in seen:
            seen.add(p)
            uniq.append(p)
    return uniq


def _cgroup_oom_kill_count():
    """父进程侧读取 cgroup 的累计 oom_kill 计数；读不到返回 None。"""
    for p in _cgroup_memory_files():
        try:
            with open(p, encoding="utf-8", errors="replace") as f:
                txt = f.read()
        except OSError:
            continue
        for line in txt.splitlines():
            key, _, val = line.partition(" ")
            if key == "oom_kill":
                try:
                    return int(val.strip())
                except ValueError:
                    pass
            key2, _, val2 = line.partition(":")
            if key2.strip() == "oom_kill":
                try:
                    return int(val2.strip())
                except ValueError:
                    pass
    return None


def _cgroup_memory_max_bytes():
    """父进程侧读取 cgroup 内存上限；'max' / 不可读返回 None。"""
    for p in _cgroup_memory_files():
        if not (p.endswith("memory.max") or p.endswith("memory.limit_in_bytes")):
            continue
        try:
            with open(p, encoding="utf-8", errors="replace") as f:
                raw = f.read().strip()
        except OSError:
            continue
        if raw in ("max", ""):
            continue
        try:
            v = int(raw)
        except ValueError:
            continue
        if v > 0 and v < (1 << 60):          # v1 的"无限制"是接近 2^63 的大数
            return v
    return None


def _rusage_children_maxrss_kb():
    """父进程侧 `getrusage(RUSAGE_CHILDREN).ru_maxrss`（Linux 单位 KB）。"""
    if _resource is None:
        return None
    try:
        ru = _resource.getrusage(_resource.RUSAGE_CHILDREN)
        return int(getattr(ru, "ru_maxrss", 0)) or None
    except (OSError, ValueError, AttributeError):
        return None


def _observe_resources():
    """父进程侧资源观测（F2 的真实实现；候选代码不在本进程，写不进来）。"""
    obs = {
        "observer": "parent",
        "cgroup_oom_kill": _cgroup_oom_kill_count(),
        "cgroup_memory_max_bytes": _cgroup_memory_max_bytes(),
        "rusage_children_maxrss_kb": _rusage_children_maxrss_kb(),
        "disk_free_bytes": None,
        "gpu_free_bytes_min": None,
        "gpu_total_bytes": None,
    }
    try:
        obs["disk_free_bytes"] = int(shutil.disk_usage(tempfile.gettempdir()).free)
    except OSError:
        pass
    gpu = getattr(_observe_resources, "_gpu_sampler", None)
    if gpu is not None:
        obs["gpu_free_bytes_min"] = gpu.free_min
        obs["gpu_total_bytes"] = gpu.total
    return obs


def _query_gpu_mem():
    """可选：用 nvidia-smi 采样显存（不建 CUDA 上下文、不 import torch）。"""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None, None
    try:
        r = subprocess.run(
            [exe, "--query-gpu=memory.free,memory.total",
             "--format=csv,noheader,nounits"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=8)
    except (OSError, subprocess.SubprocessError):
        return None, None
    free, total = [], []
    for line in r.stdout.decode("utf-8", "replace").splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 2:
            continue
        try:
            free.append(int(float(parts[0])) * 1024 * 1024)
            total.append(int(float(parts[1])) * 1024 * 1024)
        except ValueError:
            continue
    if not free:
        return None, None
    return min(free), max(total)


class _GpuMemSampler(threading.Thread):
    """后台采样显存余量（父进程侧观测，用于佐证真实 GPU OOM）。

    ★ 只在 nvidia-smi 可用时启动；5s 一次、进程退出前 stop()。采样本身失败
      一律静默（不把观测能力不足变成候选的罚分）。
    """

    def __init__(self, interval=5.0):
        threading.Thread.__init__(self, daemon=True)
        self.interval = interval
        self.free_min = None
        self.total = None
        self._stop_ev = threading.Event()

    def run(self):
        while not self._stop_ev.is_set():
            free, total = _query_gpu_mem()
            if free is not None:
                self.free_min = free if self.free_min is None else min(self.free_min, free)
                self.total = total
            self._stop_ev.wait(self.interval)

    def stop(self):
        self._stop_ev.set()
        try:
            self.join(timeout=10)
        except RuntimeError:
            pass


def _corroborate_resource_failure(before, after, rc):
    """父进程侧资源佐证。返回 (is_resource: bool, detail: str)。

    **只有**下列任一父进程证据成立才把失败判为 resource（基础设施）：
      ① cgroup memory.events 的 oom_kill 计数出现增量（真实 OOM-killer）；
      ② RUSAGE_CHILDREN 的 ru_maxrss ≥ cgroup memory.max 的 95%；
      ③ GPU 采样到的最低空闲显存 ≤ 总显存的 5%（真实显存耗尽）；
      ④ 失败时刻磁盘剩余 < DISK_MIN_FREE_BYTES。
    否则返回 (False, "no parent-side evidence")，调用方按候选侧 −10 处理。
    """
    b = before if isinstance(before, dict) else {}
    a = after if isinstance(after, dict) else {}
    ev = []
    ob, oa = b.get("cgroup_oom_kill"), a.get("cgroup_oom_kill")
    if isinstance(ob, int) and isinstance(oa, int) and oa > ob:
        ev.append("cgroup oom_kill %d->%d" % (ob, oa))
    lim = a.get("cgroup_memory_max_bytes")
    rss = a.get("rusage_children_maxrss_kb")
    if isinstance(lim, int) and lim > 0 and isinstance(rss, int):
        if rss * 1024 >= int(0.95 * lim):
            ev.append("rusage maxrss %dKB >= 95%% of memory.max %dB" % (rss, lim))
    gf, gt = a.get("gpu_free_bytes_min"), a.get("gpu_total_bytes")
    if isinstance(gf, int) and isinstance(gt, int) and gt > 0 and gf <= int(0.05 * gt):
        ev.append("GPU min free %d <= 5%% of total %d" % (gf, gt))
    df = a.get("disk_free_bytes")
    if isinstance(df, int) and df < DISK_MIN_FREE_BYTES:
        ev.append("disk free %d < %d" % (df, DISK_MIN_FREE_BYTES))
    if ev:
        return True, "; ".join(ev)
    return False, ("no parent-side OOM/disk/GPU evidence (rc=%r; "
                   "a candidate-generated signal is NOT infra)" % (rc,))


def _observe_train_failure(rc, out_bytes, elapsed, timeout, spawn_exc=None,
                           timed_out=False, resource_before=None,
                           resource_after=None):
    """父进程侧观测训练失败，返回**候选不可写**的 train_meta 结构化字段。

    参数全部来自 train_one 的父进程观测点（Popen/communicate/getrusage/
    cgroup/disk/nvidia-smi），不含任何来自候选 stdout 解析的文本标记。返回 dict：
      {"infra_signal": "timeout"|"resource"|"environment"|None,
       "detail": <父进程侧证据>, "observer": "parent", "resource_evidence": ...}

    ★ v25.5.10（F1）：rc<0 **不再自动**等于 resource。第 6 轮实现只看
      `signal in (SIGKILL, SIGTERM, SIGABRT)`，而候选可以 `os.kill(os.getpid(),
      SIGKILL)` 自造负退出码 ⇒ 判 resource ⇒ 逃掉 −10（第 6 轮 QA 两路独立复现）。
      现在要求 `resource_after` 提供父进程侧佐证；无佐证时 infra_signal 保持
      None（⇒ 候选侧 −10），并把"无佐证"写进 detail 供审计。
    """
    meta = {"observer": "parent", "infra_signal": None, "detail": None,
            "resource_evidence": None}
    if timed_out:
        meta["infra_signal"] = "timeout"
        meta["detail"] = ("parent observed communicate TimeoutExpired after %ss" % timeout)
        return meta
    if spawn_exc is not None:
        meta["infra_signal"] = "environment"
        meta["detail"] = ("parent observed Popen failure: %s: %s"
                          % (type(spawn_exc).__name__, spawn_exc))
        return meta
    if isinstance(rc, int) and rc != 0:
        ok, why = _corroborate_resource_failure(resource_before, resource_after, rc)
        meta["resource_evidence"] = why
        if ok:
            meta["infra_signal"] = "resource"
            meta["detail"] = ("parent-side resource evidence: %s" % why)
            return meta
        if isinstance(rc, int) and rc < 0:
            meta["detail"] = ("child terminated by signal %d but %s"
                              % (-rc, why))
    return meta


def train_one(solution_dir, dataset_path, steps, seed, timeout):
    """调用候选的 train.py 训练一个 seed。返回 (rc, 墙钟, stdout, train_meta)。

    ★ v25.5.9：新增第 4 个返回值 train_meta（父进程侧可信观测），供
      _train_failure_is_infra 判定 infra；详见上方「父进程侧可信观测」小节。
    """
    code = os.path.join(solution_dir, "tdmpc2")
    cmd = [
        # ★ -s（2026-10-29，P0-C/F-10）：训练子进程同样禁用用户级 site-packages，
        #   否则候选可在 ~/.local/.../site-packages/sitecustomize.py 落一段启动即执行的代码。
        sys.executable, "-s", "train.py",
        "hydra/launcher=basic",
        "task=hopper-hop",
        "model_size=5",
        "steps=%d" % steps,
        "seed=%d" % seed,
        "eval_freq=%d" % max(steps, 1),   # ★ 关掉训练期 eval，评测只在本进程做
        "eval_episodes=1",
        "exp_name=verify_seed%d" % seed,
        # ★★ 绝不能传 disable_wandb=true，也**不能**把 wandb_project/entity 设成
        #   "none"：官方 logger.py:119 的分支条件是
        #       disable_wandb or project=='none' or entity=='none'
        #   命中后它会连带 cfg.save_agent=False ⇒ 训练完不落盘权重 ⇒ 无从评测。
        #   改用 WANDB_MODE=offline（见下方 env）：wandb 只写本地目录，不出网，
        #   save_agent 保持 true。
        "wandb_project=harbor_verify",
        "wandb_entity=harbor_verify",
        "save_video=false",
        "dataset_path=%s" % dataset_path,
    ]
    env = dict(os.environ)
    # ★★ 2026-10-29 整改（P0-C，阻断级）：原来这段注释声称「在 cwd 之外的临时
    #   目录放一个 sitecustomize.py，把可信 envs 顶到最前」，但实现里既没有
    #   sitecustomize，也没有 -P。而且仅靠 sys.path 顺序根本解决不了：
    #   Python 把脚本目录（=code）插在 sys.path[0]，PYTHONPATH 永远排在它后面
    #   ⇒ `from envs import make_env` 解析到候选自带的 envs/，不是可信副本。
    #   现改为：trusted_env/ 随包提供 envguard + sitecustomize，用 meta_path
    #   import 钩子把 envs 钉到可信副本（不依赖 sys.path 顺序，也不依赖 -P；
    #   镜像 base 为 python3.9 + Ubuntu 20.04，没有 -P 选项）。
    #   PYTHONPATH 仍置前，作为第二道。
    env["PYTHONPATH"] = TRUSTED_ENV_DIR + os.pathsep + env.get("PYTHONPATH", "")
    env["VERIFY_TRUSTED_ENV"] = TRUSTED_ENV_DIR
    env["MUJOCO_GL"] = "osmesa"
    env["LAZY_LEGACY_OP"] = "0"
    env["WANDB_MODE"] = "offline"
    env["WANDB_SILENT"] = "true"
    env["HYDRA_FULL_ERROR"] = "1"

    # QA10/H03：候选训练降权（root → verifier）。user= 要求当前进程有权 setuid
    # （Verifier 入口以 root 启动时满足）。
    # ★ 2026-10-29（v25.1）：**root 却拿不到降权用户 ⇒ 拒绝启动**，不再静默退回 root。
    #   静默退回等于让候选以 root 改写评分器，属 fail-open；这里改成
    #   privilege_drop_unavailable（归 infra：不出分、不判 -1），与评测侧一致。
    run_user = _candidate_user()
    if run_user is None and _is_root():
        log("FATAL: root 身份下无可用降权用户 ⇒ 本场不出分（privilege_drop_unavailable）")
        # ★ v25.5.9：privilege_drop 属父进程侧环境故障 —— 用 train_meta 结构化字段
        #   背书（旧实现靠 output 里的 "privilege_drop_unavailable" 文本命中 infra
        #   标记词，属"候选 stdout 文本当判据"的同类问题；这里改为父进程信令）。
        return 1, 0.0, ("privilege_drop_unavailable: root 身份下无 verifier 用户，"
                        "拒绝以 root 运行候选训练"), {
            "observer": "parent", "infra_signal": "environment",
            "detail": "no verifier drop user while root (parent-side precondition)"}
    _drop_env(env, run_user)

    # ★ v25.5.10（F2）：spawn 前先取一份父进程侧资源基线（cgroup oom_kill /
    #   rusage / 磁盘 / 显存）。失败后与 after 快照比对，只有出现**增量或触顶**
    #   才允许把失败判成 resource（真实 OOM / 磁盘满），rc<0 本身不再是证据。
    res_before = _observe_resources()
    _sampler = None
    if shutil.which("nvidia-smi"):
        try:
            _sampler = _GpuMemSampler()
            _sampler.start()
            _observe_resources._gpu_sampler = _sampler
        except RuntimeError:
            _sampler = None

    t0 = time.time()
    try:
        p = subprocess.Popen(cmd, cwd=code, env=env, user=run_user,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             start_new_session=True)
    except (OSError, ValueError) as e:
        if _sampler is not None:
            _sampler.stop()
            _observe_resources._gpu_sampler = None
        if _is_root():
            # ★ 同上：root 下启动不了降权进程 ⇒ 不能退回 root 跑，必须 fail-closed。
            log("FATAL: 以 %s 启动候选训练失败（%s），root 下不退回当前用户" % (run_user, e))
            return 1, 0.0, ("privilege_drop_unavailable: 以 %s 启动候选训练失败（%s）"
                            % (run_user, e)), {
                "observer": "parent", "infra_signal": "environment",
                "detail": "parent Popen(%s) failed: %s: %s" % (run_user, type(e).__name__, e)}
        # 非 root：本来就没有特权可降，退回当前用户是等价行为（镜像外手工调试常见）
        log("WARN: 以 %s 用户启动候选训练失败（%s），非 root 环境退回当前用户" % (run_user, e))
        p = subprocess.Popen(cmd, cwd=code, env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             start_new_session=True)
    # ★ 2026-10-29：**必须在这里就把 pgid 记下来**。communicate() 返回后直接子进程
    #   已被 reap，再去 os.getpgid(p.pid) 会抛 ProcessLookupError（OSError 子类）
    #   被 except 吞掉 ⇒ 组信号一次都没发，等于没做清理（实测确认）。
    #   start_new_session=True 保证子进程是 session/group leader，故 pgid == pid；
    #   组内只要还有成员（如 double-fork 出来的守护），killpg 依然有效。
    pgid = p.pid
    try:
        out, _ = p.communicate(timeout=timeout)
        rc = p.returncode
        payload = out.decode("utf-8", "ignore")
    except subprocess.TimeoutExpired:
        try:
            os.killpg(pgid, signal.SIGKILL)
        except OSError:
            try:
                p.kill()
            except OSError:
                pass
        try:
            p.communicate(timeout=30)
        except Exception:
            pass
        # ★ v25.5.9：124 是父进程 TimeoutExpired 分支生成的哨兵，配 train_meta 的
        #   受信 "timeout" 字段一并下传；不再依赖 output 文本 "TIMEOUT after"。
        # ★ v25.5.10：附带父进程侧资源快照（超时归因不依赖它，但留档供审计）。
        res_after = _observe_resources()
        meta = _observe_train_failure(124, None, time.time() - t0, timeout,
                                      timed_out=True,
                                      resource_before=res_before,
                                      resource_after=res_after)
        meta["resource_snapshot"] = res_after
        if _sampler is not None:
            _sampler.stop()
            _observe_resources._gpu_sampler = None
        return 124, time.time() - t0, "TIMEOUT after %ds" % timeout, meta
    # ★★ 正常退出也要清组：候选可以让 train.py 先 double-fork 一个守护进程再
    #   os._exit(0)，此时 rc=0、收据当场一致，守护进程稍后再改写代码。
    try:
        os.killpg(pgid, signal.SIGKILL)
    except OSError:
        pass
    # ★ v25.5.10：父进程侧资源快照（F2 的真实实现：getrusage / cgroup / disk /
    #   GPU）。rc<0 时用它佐证 OOM；无佐证则保持 infra_signal=None（候选 −10）。
    res_after = _observe_resources()
    meta = _observe_train_failure(rc, out, time.time() - t0, timeout,
                                  resource_before=res_before,
                                  resource_after=res_after)
    meta["resource_snapshot"] = res_after
    if _sampler is not None:
        _sampler.stop()
        _observe_resources._gpu_sampler = None
    return rc, time.time() - t0, payload, meta


def load_agent(solution_dir, seed):
    """定位候选产出的 agent 权重文件。返回 (path, err)。

    ★ 2026-10-29：不再只认写死的一条路径。
      权重落点由候选的 `common/parser.py` 决定
      （`work_dir = logs / task / seed / exp_name`），而 `parser.py` 属候选可改文件、
      题面的协议锁也没锁 `work_dir` ⇒ 候选调整日志布局是**合法**的。
      只认规范路径会把这类正常候选判成"没交权重"。
      顺序：规范路径 → logs/ 下任意 *.pt（final.pt 优先，其次取最新）。
      回落只在**快照内**做，不读活树（快照已单独补拷 .pt，见 _snapshot_solution）。
    """
    ckpt_dir = os.path.join(solution_dir, "tdmpc2", "logs", "hopper-hop",
                            str(seed), "verify_seed%d" % seed, "models")
    if os.path.isdir(ckpt_dir):
        cands = sorted(f for f in os.listdir(ckpt_dir) if f.endswith(".pt"))
        if cands:
            # 官方 save_agent(identifier='final') → final.pt 优先
            if "final.pt" in cands:
                return os.path.join(ckpt_dir, "final.pt"), None
            return os.path.join(ckpt_dir, cands[-1]), None

    found = []
    for dp, dn, fn in os.walk(solution_dir):
        dn[:] = [d for d in dn if d not in _WEIGHT_SCAN_SKIP_DIRS]
        if os.path.basename(dp) != "models":
            continue
        for f in sorted(fn):
            if f.endswith(".pt"):
                found.append(os.path.join(dp, f))
    if found:
        finals = [p for p in found if os.path.basename(p) == "final.pt"]
        pool = finals or found
        pick = sorted(pool, key=lambda p: os.path.getmtime(p))[-1]
        log("load_agent: 规范路径无权重，回落到 %s" % os.path.relpath(pick, solution_dir))
        return pick, None

    return None, ("checkpoint_missing: 规范路径 %s 无 .pt，整个候选目录下也未找到"
                  "任何 models/*.pt（官方 logger 在 disable_wandb 时会关掉 save_agent，"
                  "须确认 save_agent=true 且未 disable_wandb；"
                  "权重必须落在候选目录内，写到目录外的绝对路径视为未交付）" % ckpt_dir)


def build_eval_cfg(solution_dir, seed_offset):
    """
    构造评测用 cfg。

    ★ 2026-10-24 重写（官方二次质检 QA05 明确不通过）。
    旧实现直接 `OmegaConf.load(候选的 config.yaml)` 并只覆盖少数字段，
    导致「题面宣称固定的评测协议」实际可由候选改动 —— 与题面硬边界矛盾。

    新实现（以可信骨架为基座 + 方法面白名单）：
      1. 读 tests/protocol_config.yaml（可信副本，候选不可写）
      2. 只允许候选覆盖 method_keys_allowed 里的键（方法面，题面第 5 节开放项）
      3. 协议键一律以可信骨架为准，候选写入无效
      4. 最终生效的方法面取值记入 **reward_detail.json** 的 method_config，供审计
         （reward.json 受 Harbor 数值合同限制只放有限数值，不放嵌套结构）

    另：plan() / _estimate_value_iq() / act() 的**实现源码**由 hard_gate.py 的
    G6（check_planner_frozen）做 AST 比对（数值超参可调，实现不许改）。
    此处不再做第二套哈希校验 —— 原 verify_planner_frozen() 已删除，原因见其原位注释。
    """
    from omegaconf import OmegaConf

    proto = OmegaConf.load(PROTOCOL_CONFIG_PATH)
    allowed = set(proto.get("method_keys_allowed", []))
    proto.pop("method_keys_allowed", None)

    cfg_path = os.path.join(solution_dir, "tdmpc2", "config.yaml")
    if not os.path.isfile(cfg_path):
        raise FileNotFoundError("候选缺少 config.yaml：%s" % cfg_path)
    cand = OmegaConf.load(cfg_path)

    # ① 基座 = 可信协议值
    cfg = OmegaConf.create(OmegaConf.to_container(proto, resolve=False))

    # ② 只接受白名单内的候选覆盖
    #   ★ 2026-10-24 修正：候选 config 里存在大量 `???` 占位符
    #     （seed_steps / obs_shape / task_title 等，由 parse_cfg 或训练期派生）。
    #     直接 cfg[k] = cand[k] 会触发 MissingMandatoryValue。
    #     这里跳过所有未解析的 `???`，评测期用不到的值不拷贝。
    from omegaconf import OmegaConf as _OC
    accepted, rejected, skipped_missing = {}, [], []
    for k in cand.keys():
        if k not in allowed:
            if k in cfg:
                rejected.append(k)          # 试图覆盖协议键 —— 忽略并记录
            continue
        try:
            v = cand[k]
        except Exception:
            skipped_missing.append(k)       # ??? 未解析，跳过
            continue
        if isinstance(v, str) and v == "???":
            skipped_missing.append(k)
            continue
        cfg[k] = v
        accepted[k] = v

    # ③ 协议键强制回写（防止候选通过 defaults/插值绕过）
    cfg.task = "hopper-hop"
    cfg.obs = "state"
    cfg.model_size = 5
    cfg.multitask = False
    cfg.task_dim = 0
    cfg.tasks = [cfg.task]
    cfg.eval_mode = True
    cfg.mpc = True
    cfg.seed = seed_offset
    cfg.save_agent = False
    cfg.save_video = False
    cfg.disable_wandb = True
    cfg.dataset_path = "/dev/null"
    cfg.exp_name = "verifier_eval"
    cfg.work_dir = "/tmp/verifier_eval_workdir"
    cfg.task_title = cfg.task.replace("-", " ").title()

    # ④ 派生量（依赖上面已锁死的键）
    cfg.bin_size = (cfg.vmax - cfg.vmin) / (cfg.num_bins - 1)
    cfg.iterations = int(cfg.get("iterations", 1))
    cfg.episode_lengths = [cfg.get("episode_length", 1000)]

    # ⑤ 审计信息：方法面实际生效值 + 被拒绝的越权覆盖
    global _LAST_METHOD_CONFIG
    _LAST_METHOD_CONFIG = {
        "accepted_method_keys": accepted,
        "rejected_protocol_overrides": sorted(set(rejected)),
        "skipped_missing_placeholders": sorted(set(skipped_missing)),
        "protocol_locked": {
            "task": "hopper-hop", "model_size": 5,
            "eval_episodes": int(cfg.eval_episodes), "eval_mode": True, "mpc": True,
        },
    }
    return cfg


# ★★★ 2026-10-26 删除 verify_planner_frozen()（原 318-378 行）
#
# 该函数从未被任何代码调用（全包 grep 只有定义），属死代码；且实现方式有安全缺陷：
#   它用 importlib.import_module("tdmpc2") 在**当前进程**里 import 候选模块并取得
#   TDMPC2 类 —— 本进程是 test.sh 拉起的 root 父子进程，一旦被调用就等于
#   让候选代码取得可信文件属主权限，直接违反 QA10/H03 的降权隔离要求。
#
# 正确的 planner 冻结校验在 hard_gate.py 的 G6（check_planner_frozen）：
#   纯 AST 比对，不 import、不执行候选代码，冻结面为 plan / _estimate_value_iq / act。
#   （act() 于 2026-10-26 补入 —— 原缺它，候选可改写 act 绕过 planner 协议。）
#
# 保留此说明是为了让复核方看到"删了、为什么删、去哪看替代实现"，避免被当成丢失。


def eval_agent_isolated(ckpt_path, episodes, solution_dir, seed_offset, timeout):
    """父进程持有环境与 reward；降权子进程只返回动作（P0-A，2026-10-29）。

    ★ 与旧实现的差别（这是本次阻断级修复的核心）：
      旧：子进程跑环境 + 算 reward + 写 --out JSON；父进程 json.load 后直接采信
          d["episode_reward"]。候选模块在 make_env 之前执行 ⇒ 可先写分数再
          os._exit(0)，真实环境一次都没建。
      新：父进程 build_eval_cfg + make_env + env.step + 累加 reward；
          子进程只做 TDMPC2.act(obs) → action。父进程不再接受任何来自子进程的
          分数，也不再把它能写的路径当参数交出去。

    返回 (episode_reward_mean, episode_success_mean, per_episode_success, err)
    """
    import numpy as np
    import torch            # QA06：TensorWrapper.step 要求 torch.Tensor（见 :599 注释）
    from omegaconf import OmegaConf

    run_user = _candidate_user_strict()
    if run_user is None:
        return None, None, None, "privilege_drop_unavailable"

    # 父进程只 import 可信 envs，绝不 import 候选代码
    os.environ.setdefault("MUJOCO_GL", "osmesa")
    if TRUSTED_ENV_DIR not in sys.path:
        sys.path.insert(0, TRUSTED_ENV_DIR)
    from envs import make_env                    # noqa: E402

    try:
        cfg = build_eval_cfg(solution_dir, seed_offset)  # 同时写 _LAST_METHOD_CONFIG
    except ImportError as e:
        # 缺依赖属环境问题，与候选无关
        return None, None, None, "eval_env_failed: missing dependency %s" % e
    except Exception as e:
        # ★ build_eval_cfg 会读候选的 tdmpc2/config.yaml（protocol_config.yaml 随包
        #   且在冻结面清单里）。坏 YAML / 缺 config.yaml 属候选侧；原来这里没有 try，
        #   异常会在**父进程**抛出 → 整个 verifier 崩 → test.sh 判 infra（不出分），
        #   又是一条"一行坏配置躲开 -1"的通道。
        return (None, None, None,
                "candidate_config_invalid: %s: %s" % (type(e).__name__, e))
    try:
        env = make_env(cfg, test=True)
    except Exception as e:
        # 与候选无关（可信 envs + 已被协议锁的 cfg），属基础设施失败；给它一个明确
        # 前缀，让 _INFRA_FAULT_PREFIXES 中的 eval_env_failed 有真实产生点，
        # 而不是一条永不命中的死白名单。
        return None, None, None, "eval_env_failed: %s: %s" % (type(e).__name__, e)

    tmpdir = tempfile.mkdtemp(prefix="eval_cfg_", dir="/tmp")
    logf_path = os.path.join(tmpdir, "policy_child.log")
    # ★ 2026-10-29：cfg 不再落盘，改由 stdin 首帧下发（见 policy_server）。
    #   原因：mkdtemp 固定 0700 且属主是父进程(root)，子进程以 verifier 身份
    #   无法 traverse ⇒ 读 cfg 直接 PermissionError。日志文件不受影响：
    #   它由父进程打开后以 fd 继承给子进程，不需要子进程按路径访问。
    # ★ 子进程以 -s -E 启动 ⇒ PYTHONPATH / VERIFY_TRUSTED_ENV 会被忽略，
    #   故不再设置（envguard 由子进程按文件路径显式安装）。
    child_env = dict(os.environ)
    child_env["MUJOCO_GL"] = "osmesa"
    child_env["LAZY_LEGACY_OP"] = "0"
    # ★ 2026-10-26：评测子进程同样降权，必须同步重定向 HOME（同 train_one）
    _drop_env(child_env, run_user)

    cmd = [
        # ★ -s：不加载用户级 site-packages（候选可写 ~/.local/.../site-packages，
        #        在里面放一个 sitecustomize.py 就能在评测子进程启动时执行任意代码）
        # ★ -E：忽略 PYTHON* 环境变量（候选无法用 PYTHONPATH 把 envs 指到自己的副本）
        sys.executable, "-s", "-E", os.path.abspath(__file__),
        "--mode", "policy_only",
        "--solution_dir", solution_dir,
        "--ckpt", ckpt_path,
        # ★ v25.5.10（N2）：协议管道使用专用高 fd（公开值，写在 argv 里）。
        #   低 fd 盲扫（3..63）不再命中；每条响应还须回带父进程的 request_id。
        "--proto_fd", str(POLICY_PROTO_FD),
        # cfg 由 stdin 首帧下发，不再通过命令行/临时文件传递（见 policy_server）
        # policy_only 不写任何分数文件；--out 仅为满足 CLI 合同而占位
        "--out", os.path.join(tmpdir, "unused.json"),
        "--data_root", "/dev/null",
    ]

    log("=== 降权策略子进程（user=%s, %d 回合；环境与 reward 留在父进程）==="
        % (run_user, episodes))
    killed = {"flag": False}
    rewards, succs = [], []
    err = None
    p = None
    with open(logf_path, "wb") as logf:
        p = subprocess.Popen(cmd, cwd=os.path.dirname(os.path.abspath(__file__)),
                             env=child_env, stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=logf, user=run_user)

        # ★ cfg 走 stdin 首帧下发（不落盘 ⇒ 不会踩 mkdtemp 0700 的权限坑）
        # ★ v25.5.10（N2）：首帧带 init request_id；子进程用同一个 id 回 ready/error。
        init_ok = True
        init_rid = _new_request_id()
        try:
            init_frame = {"cmd": "init", "rid": init_rid,
                          "cfg": _jsonable(OmegaConf.to_container(cfg, resolve=True))}
            p.stdin.write((json.dumps(init_frame) + "\n").encode("utf-8"))
            p.stdin.flush()
        except (BrokenPipeError, OSError) as e:
            init_ok = False
            err = "policy_subprocess_closed_at_init: %s" % e

        def _on_timeout():
            killed["flag"] = True
            try:
                p.kill()
            except OSError:
                pass

        watchdog = threading.Timer(timeout, _on_timeout)
        watchdog.start()
        try:
            if init_ok:
                # 初始化握手：只接受带 init request_id 的那一条（ready / error）
                ack, aerr = _read_bound_response(p, init_rid, killed)
                if aerr:
                    err = aerr
                elif ack.get("error"):
                    err = _CHILD_ERR_TAG + str(ack["error"])
                elif not ack.get("ready"):
                    err = "policy_subprocess_bad_init_ack"
            for _ep in range(episodes if init_ok and not err else 0):
                try:
                    obs = env.reset()
                except Exception as e:
                    # ★ 2026-11-28 返修（H04/QA06/QA09/F07）：可信父环境 reset 自身
                    #   异常（此时候选动作通道尚未介入）——用不可由子进程伪造的
                    #   父侧标记归基础设施（无分），不再被 eval_loop_exception
                    #   兜底误判成候选 −10。保留原生异常类型与诊断。
                    err = _PARENT_ENV_FAULT_TAG + "env.reset: %s: %s" % (
                        type(e).__name__, e)
                    break
                done, t, ret = False, 0, 0.0
                info = {}
                while not done:
                    rid = _new_request_id()
                    req = {"rid": rid,
                           "obs": np.asarray(obs, dtype=np.float64).reshape(-1).tolist(),
                           "t0": (t == 0)}
                    p.stdin.write((json.dumps(req) + "\n").encode("utf-8"))
                    p.stdin.flush()
                    resp, rerr = _read_bound_response(p, rid, killed)
                    if rerr:
                        err = rerr
                        break
                    if resp.get("error"):
                        # ★ 加来源标记：子进程的 error 串不可信，见 _CHILD_ERR_TAG
                        err = _CHILD_ERR_TAG + str(resp["error"])
                        break
                    _a = resp.get("action")
                    if not isinstance(_a, list):
                        # 子进程回 {"action": {"x":1}} / "abc" / null 都走这条，
                        # 而不是让 np.asarray 抛异常穿出去（那是 infra 通道）
                        err = "bad_action_type: %s" % type(_a).__name__
                        break
                    act = np.asarray(_a, dtype=np.float64)
                    # ★ 动作通道是唯一来自子进程的输入，必须自己校验再喂环境
                    if act.ndim != 1 or act.size != int(getattr(cfg, "action_dim", act.size)):
                        err = "bad_action_shape: %s (expect action_dim=%s)" % (
                            list(act.shape), getattr(cfg, "action_dim", "?"))
                        break
                    if not np.all(np.isfinite(act)):
                        err = "bad_action_nonfinite"
                        break
                    # ★★ 2026-10-30（v25.5.5，QA06）：**必须传 torch.Tensor**。
                    #   `envs/__init__.py:83` 把环境包成 `TensorWrapper`，其
                    #   `step()` 第一行是 `self.env.step(action.numpy())`（见
                    #   `envs/wrappers/tensor.py:36-40`）。这里原先把动作构造成
                    #   `np.ndarray` 直接传入 ⇒ 首步 `AttributeError: 'numpy.ndarray'
                    #   object has no attribute 'numpy'` ⇒ 被当作候选侧失败计 −1，
                    #   任何诚实候选都拿不到分数。
                    try:
                        obs, r, done, info = env.step(torch.from_numpy(act))
                    except Exception as e:
                        # ★ 2026-11-28 返修（H04/QA06/QA09/F07）：动作已通过
                        #   类型/形状/有限值三重校验，父环境 step 自身异常属
                        #   可信侧故障 ⇒ 不可伪造的父侧标记归基础设施（无分），
                        #   不落入 eval_loop_exception 候选兜底。保留原生类型与诊断。
                        err = _PARENT_ENV_FAULT_TAG + "env.step(t=%d): %s: %s" % (
                            t, type(e).__name__, e)
                        break
                    ret += float(r)
                    t += 1
                if err:
                    break
                succs.append(float(info.get("success", 0.0)))
                rewards.append(ret)

            if err is None:
                # 收尾握手：保证子进程最后一次冻结面检查结果被观察到
                try:
                    bye_rid = _new_request_id()
                    p.stdin.write((json.dumps({"cmd": "bye", "rid": bye_rid}) + "\n")
                                  .encode("utf-8"))
                    p.stdin.flush()
                    tail, terr = _read_bound_response(p, bye_rid, killed)
                    if terr:
                        err = terr
                    elif tail.get("error"):
                        err = _CHILD_ERR_TAG + str(tail["error"])
                except (BrokenPipeError, OSError):
                    err = "policy_subprocess_closed"
        except Exception as e:
            # ★★ 边界兜底（2026-10-29，第六轮复核）：父进程在「发 obs / 读回包 /
            #   解析 JSON / 转 ndarray / 步进环境」任何一步抛异常，都**默认归候选侧**。
            #   为什么必须有这一层：子进程是可控的，它能
            #     · 往协议流写非 JSON 字节 → json.loads 抛 JSONDecodeError
            #     · 回 {"action": {"x":1}}   → np.asarray(..., float64) 抛 TypeError
            #   而这里是 try…finally 无 except ⇒ 异常穿出 verifier ⇒ 非零退出
            #   ⇒ test.sh 判"基础设施错误、不出分"（比 -1 划算）。
            #   这类入口已出现四个（错误串 / 异常 / 坏 config / 坏动作类型），
            #   逐个补点只会换下一个入口，所以在边界上一次性默认拒绝。
            err = "eval_loop_exception: %s: %s" % (type(e).__name__, e)
        finally:
            watchdog.cancel()
            try:
                p.stdin.close()
            except Exception:
                pass
            try:
                p.wait(timeout=10)
            except Exception:
                try:
                    p.kill()
                except OSError:
                    pass
                try:
                    p.wait(timeout=10)
                except Exception:
                    pass

    if err is None and p is not None and p.returncode not in (0, None):
        err = "policy_subprocess_rc%d" % p.returncode
    if err is None and not rewards:
        err = "no_episode_completed"
    if err:
        try:
            with open(logf_path, encoding="utf-8", errors="replace") as f:
                tail = f.read()[-1500:]
            log("策略子进程失败：%s\n%s" % (err, tail))
        except OSError:
            log("策略子进程失败：%s" % err)
        return None, None, None, err
    # ★ 返回顺序必须与调用方一致：main() 按 (reward, success, ...) 解析
    return float(np.mean(rewards)), float(np.mean(succs)), succs, None


def _candidate_user_strict():
    """评测侧入口：语义已与 `_candidate_user()` 统一（root 拿不到降权用户即返回 None，
    调用方 fail-closed）。保留此名是为了不改调用点与既有桩测试的 monkeypatch 目标。

    ★ 2026-10-29（v25.1）：两侧原本是两套策略（评测 fail-closed / 训练静默退回 root），
      现已合并为同一实现，避免将来各自漂移。
    """
    return _candidate_user()


def _current_user():
    try:
        import pwd
        return pwd.getpwuid(os.geteuid()).pw_name
    except (KeyError, ImportError):
        return None


def eval_agent(ckpt_path, episodes, solution_dir, seed_offset=1000):
    """
    ★ 已删除（2026-10-29，定点修复 P0-A）。

    原实现把「建环境 + 跑回合 + 算 reward + 写结果文件」全放在降权子进程里，
    父进程只 json.load 那个文件并直接采信 episode_reward。而候选模块在
    `make_env` 之前就被 import —— 于是候选在模块顶层写一个
    {"episode_reward": 489.3319} 再 os._exit(0)，父进程就看到 exit 0 + 文件存在，
    真实环境一次都没建，归一化后直接满分。

    根因不是「校验不够」而是**信任边界放错**：分数由被评方所在进程产出，
    任何附加校验都可以被同一个进程伪造。现改为：
      · 环境、回合推进、reward 累加 → 只在父进程（见 eval_agent_isolated）
      · 候选代码所在子进程 → 只回答动作（见 policy_server）

    边界声明：本函数删除后，全包不再存在「子进程写分数、父进程采信」的路径。
    """


FROZEN_METHODS = ("plan", "_estimate_value_iq", "act")
_TRUSTED_FP = {}
_WRAPPER_FP = {}


def _class_body_spans(tree):
    """返回文件里每个 class TDMPC2 的行区间（同名类可能被定义多次）。"""
    import ast

    spans = []
    for node in _walk_bounded(tree):
        if isinstance(node, ast.ClassDef) and node.name == "TDMPC2":
            lo, hi = node.lineno, node.lineno
            for sub in _walk_bounded(node):
                hi = max(hi, getattr(sub, "end_lineno", None) or hi)
            spans.append((lo, hi))
    return spans


def _code_has_docstring(code):
    """`co_consts[0]` 是函数 docstring，还是普通字符串常量？

    ★ 2026-10-30（v25.5.5，QA05）：判定依据是「该常量有没有被**真实引用**」，
      因为 docstring 在不同 Python 版本里的编译形态不同：

        · 3.11 / 3.12：`RESUME; LOAD_CONST 0 (doc); POP_TOP; ...`
          —— 有加载指令，但紧随 `POP_TOP` 丢弃；
        · 3.13+      ：docstring 仍留在 `co_consts[0]`，但指令流里**完全不出现**
          （本机 3.14 实测：`with_doc` 的 consts 仍是 ('aaa',)，指令只有
          `RESUME; LOAD_SMALL_INT 1; RETURN_VALUE`）。

      所以不能用「前三条指令里有没有 LOAD_CONST 0」来判断（3.14 会永远 False）。
      `return "abc"` 这种真实使用会生成 `LOAD_CONST 0` / `RETURN_CONST 0`，
      据此与 docstring 区分。
    """
    if not code.co_consts or not isinstance(code.co_consts[0], str):
        return False
    try:
        import dis
        ins = list(dis.get_instructions(code))
        for idx, i in enumerate(ins):
            if i.opname == "LOAD_CONST" and i.arg == 0:
                # 紧跟 POP_TOP ⇒ 加载后立即丢弃，是 docstring
                if idx + 1 < len(ins) and ins[idx + 1].opname == "POP_TOP":
                    return True
                return False          # 被真实使用
            if i.opname == "RETURN_CONST" and i.arg == 0:
                return False          # 被返回，是真实常量
        return True                   # 从未被引用 ⇒ docstring（3.13+ 形态）
    except Exception:
        return False


def _code_fp(code):
    """结构化指纹：只包含**可执行字节码**及其常量/名字，忽略文件名与行号。

    为什么忽略文件名/行号：候选文件与可信副本的行号必然不同；
    为什么只看这些字段：`code.replace()` 只能改元数据（filename / firstlineno），
    **改不了 co_code**。所以「伪造元数据 + 恶意字节码」这种组合在这里必然露馅。

    ★★ 2026-10-30（v25.5.5，QA05）：**docstring 不进指纹**。
      静态 G6（hard_gate 的 `_method_dump`）一直按「剥掉 docstring 后的 AST」比对，
      运行时这里却把 docstring 当作普通常量算进 `co_consts` —— 两侧口径不一致。
      实测后果：starter 与可信副本的 `_estimate_value_iq` **方法体完全相同、只有说明
      字符串不同**，运行时被判 `frozen_method_tampered` ⇒ 诚实候选（含参考解）一律 −1。
      修法与静态侧对齐：只把「确认为 docstring 的 `co_consts[0]`」替换成占位符，
      其余常量照旧入账（不影响对真实常量的篡改检测）。
    """
    import hashlib
    import types

    _doc_idx = 0 if _code_has_docstring(code) else -1
    consts = []
    for _i, c in enumerate(code.co_consts):
        if isinstance(c, types.CodeType):
            consts.append(("code", _code_fp(c)))
        elif _i == _doc_idx:
            consts.append(("v", "<docstring>"))
        else:
            consts.append(("v", repr(c)))
    payload = repr((code.co_code, tuple(consts), code.co_names,
                    code.co_varnames, code.co_freevars, code.co_cellvars,
                    code.co_argcount, code.co_kwonlyargcount, code.co_flags))
    return hashlib.sha256(payload.encode("utf-8", "replace")).hexdigest()


def _decorator_wrapper_fp():
    """`@torch.no_grad()` 产生的包装器（`decorate_context`）的字节码指纹。

    ★ 2026-10-30（v25.2，阻断级修正）：v25/v25.1 的运行时判据取
      `TDMPC2.__dict__[name].__code__`，而三个冻结方法都带 `@torch.no_grad()` ⇒
      拿到的是 torch 的 `decorate_context` 壳（co_filename 指向
      `torch/utils/_contextlib.py`），可信侧却是 `compile(源码)` 里的**裸函数**。
      两侧口径不同 ⇒ 合规候选也被判 `frozen_method_tampered` ⇒ 一律 -1。
      实测（torch 2.13）：可信 act=646cbec1…、运行侧=4608c082…。

    为什么不能简单 `inspect.unwrap` 后比对：真正执行的是**壳**。壳可以做任何事，
    再把 `__wrapped__` 指向良性内核 —— 只比内核等于放行恶意壳。
    因此这里先要求「壳的字节码必须逐位等于 torch 真实包装器」，再比内核。
    壳代码与所包函数无关（闭包只捕获 self），故对三个方法共用同一个指纹。
    """
    if _WRAPPER_FP.get("fp"):
        return _WRAPPER_FP["fp"]
    import torch

    def _probe():            # 被包函数体不参与指纹，仅用于取壳
        return None

    fp = _code_fp(torch.no_grad()(_probe).__code__)
    _WRAPPER_FP["fp"] = fp
    return fp


def _wrapped_from_closure(fn):
    """从闭包单元里取「被装饰器实际调用」的那个函数；取不到返回 None。

    ★ 2026-10-30（v25.4）：`__wrapped__` 是普通可写属性，可被指到任意良性函数；
      而真壳执行的是闭包里的 `func` cell。故内核指纹只能从 cell 取，
      再要求 `__wrapped__` 与该 cell 是同一对象，两处对账才闭合「伪 __wrapped__」。

    ★ 不能按「唯一 callable 的 cell」来找：torch 的 `decorate_context` 闭包里有
      **两个** 都带 `__code__` 的单元 —— `ctx_factory`（绑定方法）与 `func`。
      按 `co_freevars` 里的名字精确定位 `func` 才可靠（字节码已与真壳逐位相等，
      故 freevars 顺序也必然一致）。
    """
    code = getattr(fn, "__code__", None)
    free = getattr(code, "co_freevars", ()) if code is not None else ()
    if "func" not in free:
        return None
    idx = list(free).index("func")
    cells = getattr(fn, "__closure__", None) or ()
    if idx >= len(cells):
        return None
    try:
        v = cells[idx].cell_contents
    except ValueError:
        return None
    # ★ 2026-10-30（v25.5.1，V255-F02）：必须是**普通函数**，不能是任意可调用对象。
    #   实测绕过：`cell.cell_contents` 自 3.8 起可写，候选塞一个代理对象进去 ——
    #   该对象自带 `__code__ = <可信 act 的 code>`，于是 `_code_fp(proxy.__code__)`
    #   与可信实现逐位相等，`callable()` 也满足；但真正执行的是 `proxy.__call__`，
    #   返回任意动作。判据锚在 `__code__` 上，而 `__code__` 只是可写属性。
    #   收紧为 FunctionType 后，代理对象（非函数）直接被拒；torch 的
    #   `decorate_context` 闭包里 `func` 本来就是普通函数，不影响合规候选。
    if isinstance(v, types.FunctionType):
        return v
    return None


def _trusted_method_fps(trusted_py):
    """用**同一个解释器**编译可信源文件，取三个冻结方法的字节码指纹。

    这样得到的字节码与候选侧同为「类体内编译」的产物，可以直接逐位比较；
    不依赖 import（不引入 torch/mujoco），也不依赖行号。
    """
    if _TRUSTED_FP.get("path") == trusted_py and _TRUSTED_FP.get("fps"):
        return _TRUSTED_FP["fps"]
    import types

    with open(trusted_py, encoding="utf-8") as f:
        mod = compile(f.read(), trusted_py, "exec")
    fps = {}
    stack = [mod]
    while stack:
        code = stack.pop()
        for c in code.co_consts:
            if not isinstance(c, types.CodeType):
                continue
            if c.co_name == "TDMPC2":
                for m in c.co_consts:
                    if isinstance(m, types.CodeType) and m.co_name in FROZEN_METHODS:
                        fps[m.co_name] = _code_fp(m)
            stack.append(c)
    _TRUSTED_FP["path"] = trusted_py
    _TRUSTED_FP["fps"] = fps
    return fps


def _globals_ident_ok(fn):
    """内核的 `__globals__` 必须**就是**其所属模块的 `__dict__`。

    ★ 2026-10-30（v25.5.1，V2551-F-RC）：`types.FunctionType(code, dict(...))` 可以在
      **完全不动字节码**的前提下换掉整张全局表 —— `act` / `plan` / `_estimate_value_iq`
      里的 LOAD_GLOBAL（实测用到 `torch`、`np`、`int`、`range`）会全部被重定向，
      而 `_code_fp` 只看字节码，看不出来。

      实测载荷（内嵌在 `__init__` 里，静态 G6 匹配不到 `self.__class__` 这个接收者）：
      ```python
      _bare = TDMPC2.__dict__["act"].__wrapped__
      _g = dict(_bare.__globals__); _g["torch"] = _EvilTorch()
      self.__class__.act = types.FunctionType(_bare.__code__, _g, "act")
      ```
      结果：静态 rc=0、三关（FunctionType / 字节码 / 同对象）全过、实际执行用恶意 torch。

      判据用**身份**比较而非内容比较：候选可以自造 dict 并把 `__name__` 填成 "tdmpc2"，
      但造不出与 `sys.modules["tdmpc2"].__dict__` **同一个对象**的 dict。

      边界（不夸大）：候选若直接改**真模块 dict**（`fn.__globals__["torch"] = evil`），
      本条拦不住 —— 那属于"改模块级全局变量"，与改 `common/world_model.py` 同性质，
      只能靠静态扫描与人工审计。

      **适用前提（写下来，避免误用）**：被检函数必须来自一个**已注册到 `sys.modules`
      的模块**。真实评测路径是 `from tdmpc2 import TDMPC2`，天然满足；但若在测试里用
      `exec(code, {})` 造类，`fn.__module__` 会是 None、`sys.modules` 里查不到，
      合规实现会被误判为违规（本机实测踩过：selfcheck C3 与 RT-1 用例各误报一次）。
      写测试夹具时应 `sys.modules['<临时名>'] = ModuleType(...)` 并用它的 `__dict__`
      承载 exec，与真实导入形态保持一致。
    """
    g = getattr(fn, "__globals__", None)
    if not isinstance(g, dict):
        return False
    mod = sys.modules.get(getattr(fn, "__module__", None) or "")
    return mod is not None and g is mod.__dict__


def frozen_method_violation(agent_cls, cand_py, trusted_py):
    """P0-B 运行时判定：三个冻结方法的**运行时字节码**是否等于可信实现。返回违规描述或 None。

    ★ 为什么必须有这一层：G6 是**静态**比对，只看类体内那几个 def 的 AST。
      模块级改写（type.__setattr__ / 别名 / 动态属性名 / 类名重绑定）以及
      「语法错误文件当载荷容器再 exec」都在运行时才生效，静态黑名单永远可能漏。

    ★ 为什么不能只查 __qualname__ / co_filename / co_firstlineno：
      三者都是**可写元数据**，`fn.__qualname__ = ...` 与
      `code.replace(co_filename=..., co_firstlineno=...)` 就能伪造；
      而 `code.replace` 改不了 co_code。所以判定锚点必须是字节码本身。
    """
    import ast

    try:
        with open(cand_py, encoding="utf-8") as f:
            tree = _parse_bounded(f.read(), cand_py)
    except (SyntaxError, OSError, FrozenAstBudgetExceeded) as e:
        return "tdmpc2.py 不可解析/超出预算：%s" % e
    if not _class_body_spans(tree):
        return "tdmpc2.py 中找不到 class TDMPC2"

    try:
        trusted = _trusted_method_fps(trusted_py)
    except (SyntaxError, OSError) as e:
        return "可信基准不可编译：%s" % e

    for name in FROZEN_METHODS:
        fn = agent_cls.__dict__.get(name)
        # ★ 2026-10-30（v25.5.1，V2551-F-RD）：外层必须是普通函数。
        #   非函数对象只要自带 `__code__` / `__closure__` / `__wrapped__` 三属性，
        #   就能同时骗过"类型/字节码/同对象"三条判据（它们都只读属性、不验真身）。
        if not isinstance(fn, types.FunctionType):
            return ("%s 不是普通函数（实际类型 %s）—— 代理对象/描述符只要自带 "
                    "__code__/__closure__/__wrapped__ 即可骗过字节码判据"
                    % (name, type(fn).__name__))
        code = getattr(fn, "__code__", None)
        if code is None:
            return "%s 不在 TDMPC2.__dict__（被继承/顶替，或不是普通函数）" % name
        if name not in trusted:
            continue          # 基准缺该方法属基准维护问题，不冤枉候选
        fp = _code_fp(code)
        if fp == trusted[name]:
            # 裸函数路径：字节码相同还不够，全局表也必须是本模块的
            if not _globals_ident_ok(fn):
                return ("%s 的 __globals__ 不是其所属模块的 __dict__ —— "
                        "FunctionType(code, 自造全局表) 可在不改字节码的前提下重定向 "
                        "torch/np/int/range" % name)
            continue          # 裸函数，且字节码与可信实现逐位一致
        # ★ 2026-10-30（v25.4）：允许「已知上下文装饰器外壳」，但内核必须**从闭包单元取**。
        #
        #   为什么不能信 `__wrapped__`：它只是普通可写属性。实测（v25.3）构造
        #   「真壳 + 闭包 cell 换成恶意函数 + `__wrapped__` 指向可信内核」，
        #   两层判据同时通过，而 `act()` 实际返回伪造动作（HIJACK）。
        #   真壳执行的是闭包里的 `func` cell，所以唯一可信来源是 cell 本身；
        #   并额外要求 `__wrapped__` 与该 cell **是同一个对象**（防伪造元数据）。
        try:
            wrap_fp = _decorator_wrapper_fp()
        except Exception:
            wrap_fp = None
        if wrap_fp is None or fp != wrap_fp:
            return ("%s 的运行时字节码与可信实现不一致（__qualname__=%r，"
                    "定义文件=%s）—— 模块级改写或载荷注入都会命中此条"
                    % (name, getattr(fn, "__qualname__", ""), code.co_filename))
        inner = _wrapped_from_closure(fn)
        if inner is None:
            return ("%s 的外壳是 torch.no_grad()，但无法从闭包单元唯一定位被包函数"
                    "—— 拒绝放行" % name)
        if getattr(fn, "__wrapped__", None) is not inner:
            return ("%s 的 __wrapped__ 与闭包里实际执行的内核不是同一对象"
                    "（伪造元数据）" % name)
        if _code_fp(inner.__code__) != trusted[name]:
            return ("%s 的外壳是 torch.no_grad()，但闭包内核字节码与可信实现不一致"
                    "—— 装饰器外壳下被换掉了实现" % name)
        # 内核的全局表同样要对账（V2551-F-RC 的另一条到达路径）
        if not _globals_ident_ok(inner):
            return ("%s 的闭包内核 __globals__ 不是其所属模块的 __dict__ —— "
                    "可在不改字节码的前提下重定向 torch/np/int/range" % name)
    return None


def _frozen_guard_reason(agent, agent_cls, cand_py, trusted_py):
    """返回冻结面违规原因字符串；全绿返回 None。

    ★ v25.5.8（第 4 轮）：从 policy_server 的 `_guard()` 原样抽出，供
      （a）评测子进程每一步前后复检；（b）训练失败后的 guard_only 探针复用。
      两处必须同一判据，避免「训练失败分支用一套、正常评测用另一套」。

    ★★ 2026-10-30（v25.5.1，V255-F01）：**元类检查必须是第一条**。
      自定义元类的 `__getattribute__` 会接管 TDMPC2 上的一切**类级**属性访问 ——
      包括下面 `frozen_method_violation` 里的 `agent_cls.__dict__`、
      `getattr(_cls, "__getattribute__")`、以及调用点 `TDMPC2.act(...)`。
      实测：`class TDMPC2(metaclass=_EvilMeta)` + 元类对 "act" 返回伪造实现，
      静态 G6、字节码指纹、`__getattribute__` 断言**全部放行**，
      而 `TDMPC2.act(agent, obs)` 返回候选自定动作。
      `type(x)` 是内置函数，走 C 层 Py_TYPE，不经过 `__getattribute__`，
      所以这一条本身不可被元类伪造 —— 先钉死它，后面的检查才有意义。
    """
    _cls = type(agent)
    bad = None
    if type(_cls) is not type:
        bad = ("TDMPC2 使用了自定义元类 %r —— 元类的 __getattribute__ 会接管"
               "类级属性访问，使冻结面检查与调用都落在候选代码上"
               % (type(_cls).__name__,))
    # ★★ 2026-10-30（v25.5.3，F04-NEW）：**实例的真身必须是 TDMPC2 本体**。
    #   只在类体内定义 `__new__` 并 `return object.__new__(_Fake)`（_Fake 继承
    #   TDMPC2 且覆写 act/plan）就能整条绕过四层：
    #     · 静态 G6 只比 plan/_estimate_value_iq/act，不看 __new__（旧 dunder 名单只有
    #       __getattribute__/__getattr__/__setattr__/__delattr__）
    #     · `frozen_method_violation(TDMPC2, ...)` 查的是 **类本体**，全绿
    #     · `type(_cls) is type` 仍成立（_Fake 是普通类，没有自定义元类）
    #     · `agent.__dict__` 里没有 act（覆写在 _Fake 类字典，不在实例字典）
    #   而 `agent.act(...)` 走 _Fake 的覆写 ⇒ 返回候选自定动作。
    #   `type(agent)` 走 C 层 Py_TYPE，不可被 __getattribute__ / 元类 / 代理伪造；
    #   与上面元类检查同源，两者都是「身份」而不是「视图」。
    if not bad and _cls is not agent_cls:
        bad = ("实例类型是 %r，不是 TDMPC2 本体 —— 类体内 __new__ 返回伪造子类"
               "实例可整体绕过静态 G6、字节码指纹与实例字典检查"
               % (_cls.__name__,))
    if not bad:
        bad = frozen_method_violation(agent_cls, cand_py, trusted_py)
    if not bad:
        # ★ 2026-10-30（v25.4）：`__getattribute__` / `__getattr__` 覆写可截胡
        #   所有实例属性访问 —— 静态视图（类字典、实例字典、字节码）全都完好，
        #   而 `agent.act(...)` 返回候选自定的东西。这是**派发平面**，不是字典平面。
        if getattr(_cls, "__getattribute__", None) is not object.__getattribute__:
            bad = ("__getattribute__ 被覆写 —— 实例属性访问可被截胡"
                   "（类/实例字典与字节码均无法反映）")
        elif "__getattr__" in _cls.__dict__:
            bad = "__getattr__ 被定义 —— 属性未命中时可返回任意实现"
    if not bad:
        # ★ 2026-10-30（v25.2）：实例属性遮蔽（self.act = f / self.__dict__["act"] = f）
        #   改的是**实例字典**，类字典看不出来；静态门禁已补四种形态，这里再加一道
        #   运行时兜底 —— 任一冻结方法出现在 agent.__dict__ 里即判违规。
        _inst = getattr(agent, "__dict__", None) or {}
        for _n in FROZEN_METHODS:
            if _n in _inst:
                bad = ("%s 被实例属性遮蔽（agent.__dict__ 中存在同名项，"
                       "类字典仍是可信实现但调用会被实例项截胡）" % _n)
                break
    return bad


def policy_server(solution_dir, ckpt_path, proto_fd=POLICY_PROTO_FD):
    """受限子进程入口（--mode policy_only）：只做「观测 → 动作」，不碰环境、不产分数。

    ★ P0-A（2026-10-29）：候选能伪造的只剩「动作」，而动作必须在真实环境里
      真的产生回报，才会计入分数。协议走原始 stdout；候选代码的 print 一律
      改道 stderr，避免污染协议流。

    ★★ v25.5.10（第 7 轮，N2 major 修复）：**协议 fd 提到高位 + 每条响应与
      request_id 绑定**。
      · 旧实现 `proto_fd = os.dup(1)` 落在低 fd（通常 3+）。候选模块级代码
        `for fd in range(3,64): os.write(fd, ...)` 盲扫即可命中协议流，抢先写一条
        `{"action": [...]}`，父进程 `readline()` 取走第一条 ⇒ 动作完全由候选指定。
      · 现在：父进程把协议管道 dup2 到 **POLICY_PROTO_FD=197**（经 `--proto_fd`
        argv 传入；fd 号是公开值，不是秘密），候选 3..63 盲扫够不到；
        每个观测请求带一次性 `request_id = secrets.token_hex(16)`，子进程的每条
        响应必须原样回带该 id；父进程**只接受与当前请求 id 相同的那一条**，
        其余行计数跳过，出现超过阈值的无主行即判
        `action_channel_unsolicited_lines`（候选侧违规）。
      · 边界（如实）：request_id 提供的是**绑定**，不是密码学认证 —— 候选与协议
        循环同进程，理论上读到请求后可以伪造同 id 的响应。真正的结构防线是
        「环境与 reward 在父进程、动作由可信 planner 产生」（见下）；
        request_id 消除的是**无需知道请求即可抢先注入**这一类攻击。
    """
    import numpy as np
    from omegaconf import OmegaConf

    sys.stdout.flush()
    # ★ v25.5.10（N2）：协议管道搬到专用高 fd，stdout 改道 stderr。
    os.dup2(1, proto_fd)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    proto = os.fdopen(proto_fd, "w", encoding="utf-8", buffering=1)

    # ★ 显式安装可信 envs 守卫：本子进程以 -s -E 启动，PYTHON* 环境变量一律
    #   被忽略，sitecustomize 不会加载，所以这里直接按文件路径装入。
    _eg = os.path.join(TRUSTED_ENV_DIR, "envguard.py")
    if os.path.isfile(_eg):
        import importlib.util
        _spec = importlib.util.spec_from_file_location("_verify_envguard", _eg)
        _egm = importlib.util.module_from_spec(_spec)
        _spec.loader.exec_module(_egm)
        _egm.install(TRUSTED_ENV_DIR)

    first = sys.stdin.readline()
    try:
        init = json.loads(first) if first else {}
    except ValueError:
        init = {}
    init_rid = init.get("rid") if isinstance(init.get("rid"), str) else ""
    if init.get("cmd") != "init" or not isinstance(init.get("cfg"), dict):
        proto.write(json.dumps({"rid": init_rid, "error": "bad_init_frame"}) + "\n")
        proto.flush()
        return 2
    cfg = OmegaConf.create(init["cfg"])

    # 候选方法面在前（`common` / `tdmpc2` 都在这个目录下）
    sys.path.insert(0, os.path.join(solution_dir, "tdmpc2"))

    # ★★ 2026-10-29（F-05 边界声明）：本子进程**不持有也不构造环境**，
    #   环境与 reward 都在父进程，这里只做 obs → action。
    #
    #   下面的 import 屏蔽只是**抬高成本的临时措施，不是安全边界**：
    #   它与候选代码同进程，候选一句 `sys.meta_path = [...]` 就能移除；
    #   而且 hop 的奖励是 observation（height / speed）的闭式函数，
    #   不需要任何 import 也能反推 —— 静态检查同样判定不了。
    #   因此：
    #     · 架构上真正起作用的是「环境与 reward 不在这个进程里」；
    #     · 「规划期用真奖励打分」这条由题面禁止 + 人工审计负责（见 instruction.md
    #       第 4 节与 hard_gate 的 G7-note），不在这里冒充已封堵。
    class _NoEnvImport(object):
        _ROOTS = ("envs", "dm_control", "mujoco")

        def find_spec(self, fullname, path=None, target=None):
            if fullname.split(".")[0] in self._ROOTS:
                raise ImportError(
                    "%s 在评测子进程中不可用：规划期禁止读取环境/奖励信号" % fullname)
            return None

        def invalidate_caches(self):
            return None

    sys.meta_path.insert(0, _NoEnvImport())
    for _n in [m for m in list(sys.modules) if m.split(".")[0] in ("envs", "dm_control", "mujoco")]:
        sys.modules.pop(_n, None)

    try:
        import torch
        from tdmpc2 import TDMPC2                # noqa: E402  候选代码
        agent = TDMPC2(cfg)
        agent.load(ckpt_path)
        agent.model.eval()
    except Exception as e:
        # 候选初始化失败必须回传原因，否则父进程只看到 EOF，无法区分
        # 「基础设施错误」与「候选代码违规/依赖环境」
        proto.write(json.dumps({"rid": init_rid,
                                "error": "candidate_init_failed: %s: %s"
                                % (type(e).__name__, e)}) + "\n")
        proto.flush()
        return 3

    cand_py = os.path.join(solution_dir, "tdmpc2", "tdmpc2.py")
    trusted_py = os.path.join(TRUSTED_ENV_DIR, "trusted_tdmpc2.py")

    # ★★★ 2026-10-30（v25.5.4，F-RC-FAKEMOD）：冻结面的**执行载体**改为可信副本。
    #
    #   为什么不再靠判据：`_globals_ident_ok` 用 `fn.__module__` 查 `sys.modules`，
    #   而 `__module__` 取自 globals 里的 `__name__` —— 候选自造
    #   `ModuleType("tdmpc2")`、塞进 `sys.modules`、再用它的 `__dict__` 当
    #   `FunctionType` 的全局表，身份比较就通过了（实测 BYPASS）。
    #   而且候选同进程可执行任意 Python ⇒ 任何读状态做判断的判据都可被伪造，
    #   这是第八轮同构循环的根因（裸函数→装饰器壳→闭包换核→`__getattribute__`
    #   →元类→代理对象→`FunctionType`→伪模块）。
    #
    #   结构解法：**动作不再由候选进程里的 `TDMPC2.act/plan` 产生**。
    #   `trusted_tdmpc2.py` 是 Verifier 镜像自带的可信副本，三个冻结方法与候选
    #   逐字节相同（sha256 会随解释器/版本变化，具体值以运行时 `_code_fp`
    #   实测为准；历史上曾把某一版本的常量写死，已移除以免不可复现），
    #   因此把执行载体换过去**不改变任何合规候选的行为**；而候选无论怎么伪造
    #   `TDMPC2.act`（换函数/换 globals/换模块/`__new__`），都只影响"被判不判违规"，
    #   不影响"实际产生什么动作"。
    #
    #   `_TrustedPlannerView` 只钉死三个冻结方法，其余属性（model/cfg/device/discount）
    #   一律透传候选实例 —— 候选对 `common/`（优化面、WorldModel）的合法改动照常生效。
    #
    #   ★ 用 view 而不是直接构造 `trusted.TDMPC2(cfg)`：两份 `__init__` 的 device 行不同
    #     （候选 `cuda if available else cpu`，可信 `cuda`），直接构造会改评测语义。
    #   ★ 不能加 `__slots__`：`plan()` 内部会写 `self._prev_mean = mean`，
    #     view 必须有 `__dict__` 才能承接（本机探针实测：加了 __slots__ 直接
    #     AttributeError，评测必崩）。
    class _TrustedPlannerView(object):
        def __init__(self, base):
            object.__setattr__(self, "_base", base)

        def __getattr__(self, name):
            return getattr(object.__getattribute__(self, "_base"), name)

    try:
        import importlib.util as _ilu
        _spec = _ilu.spec_from_file_location("_trusted_planner", trusted_py)
        if _spec is None or _spec.loader is None:
            raise ImportError("cannot build spec for %s" % trusted_py)
        _T = _ilu.module_from_spec(_spec)
        sys.modules["_trusted_planner"] = _T
        _spec.loader.exec_module(_T)

        def _bare(fn):
            # `@torch.no_grad()` 外壳 -> 裸内核；外层调用处已有 no_grad 上下文
            return getattr(fn, "__wrapped__", fn)

        _T_ACT = _bare(_T.TDMPC2.__dict__["act"])
        _T_PLAN = _bare(_T.TDMPC2.__dict__["plan"])
        _T_IQ = _bare(_T.TDMPC2.__dict__["_estimate_value_iq"])
        for _n, _f in (("act", _T_ACT), ("plan", _T_PLAN), ("_estimate_value_iq", _T_IQ)):
            if not isinstance(_f, types.FunctionType):
                raise TypeError("%s 不是普通函数（可信副本被污染？）" % _n)
        _TrustedPlannerView.plan = _T_PLAN
        _TrustedPlannerView._estimate_value_iq = _T_IQ
        _planner = _TrustedPlannerView(agent)
    except Exception as e:
        # ★ fail-closed：可信载体不可用就**不出分**，绝不退回候选实现。
        #   退回等于把刚拆掉的攻击面又装回去，且退回是静默的。
        proto.write(json.dumps({"rid": init_rid,
                                "error": "trusted_planner_unavailable: %s: %s"
                                % (type(e).__name__, e)}) + "\n")
        proto.flush()
        return 4

    def _guard(rid=""):
        # ★ v25.5.8：判据抽到 _frozen_guard_reason()，与训练失败后的 guard_only
        #   探针共用同一份实现（见该函数 docstring 的完整攻防说明）。
        # ★ v25.5.10（N2）：违规行同样带当前请求的 request_id，父进程按 id 绑定。
        bad = _frozen_guard_reason(agent, TDMPC2, cand_py, trusted_py)
        if bad:
            proto.write(json.dumps({"rid": rid,
                                    "error": "frozen_method_tampered: %s" % bad}) + "\n")
            proto.flush()
            raise SystemExit(0)

    _guard(init_rid)
    # ★ v25.5.10（N2）：初始化完成握手 —— 父进程在发第一个观测前先收这条带
    #   init rid 的 ready 行；初始化失败也会带同一个 rid 回 error（不再丢原因）。
    proto.write(json.dumps({"rid": init_rid, "ready": True}) + "\n")
    proto.flush()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        req = json.loads(line)
        rid = req.get("rid") if isinstance(req.get("rid"), str) else ""
        if req.get("cmd") == "bye":
            _guard(rid)                           # 收尾再做一次，确保最后一次也可见
            proto.write(json.dumps({"rid": rid, "bye": True}) + "\n")
            proto.flush()
            break
        # 每步前后各查一次：agent.load()/plan() 内部也可能临时改写 act
        _guard(rid)
        # ★★ 2026-10-30（v25.5.3，F01-DTYPE）：**必须按权重 dtype 建张量**。
        #   旧实现用 np.float64 → torch.float64，而 TDMPC2 权重（含 baseline 的
        #   final.pt，50 个张量全为 float32）是 float32，`self.model.encode(obs)`
        #   第一层 Linear 直接抛
        #     RuntimeError: mat1 and mat2 must have the same dtype, but got Double and Float
        #   ⇒ 子进程回 act_exception ⇒ 父进程按默认归因判候选 −1。
        #   即：**诚实候选一律崩**，评分链对合规提交不可用。
        #   父进程 :570 仍以 float64 序列化（JSON 数字无 dtype，只为精度），
        #   张量 dtype 由这里唯一决定，故只改此处即可；make 成 float32 与权重一致。
        obs = torch.from_numpy(np.asarray(req["obs"], dtype=np.float32)).to(agent.device)
        try:
            with torch.no_grad():
                # ★ 2026-10-30（v25.4）：用**类上取函数再显式传 self** 的静态绑定调用，
                #   不走实例属性派发 ⇒ 即使候选覆写 `__getattribute__` 也截不到 act。
                #   （`TDMPC2.act` 的属性查找走 type 的元类协议，不受实例钩子影响。）
                # ★★ 2026-10-30（v25.5.1）：调用点必须用**实例派发**，不能写成类级绑定。
                #   v25.4 曾改成 `TDMPC2.act(agent, ...)`，本意是绕开实例属性钩子；
                #   但 `Cls.attr` 走的是 `type(Cls).__getattribute__` —— 也就是**元类协议**，
                #   于是「元类 + 类头 metaclass=」成了新的劫持面（实测四层检查全过）。
                #   实例派发 `agent.act(...)` 用 `object.__getattribute__` 沿 MRO 查类属性，
                #   **不经元类**；而类体内覆写 __getattribute__ 已被静态 G6 与 _guard 拦住。
                #   两道合起来：元类由 _guard 第一条拦，实例钩子由 dunder 断言拦。
                # ★★★ 2026-10-30（v25.5.4）：**不再调用 `agent.act`**。
                #   动作由可信副本产生（`_T_ACT(_planner, ...)`），self 是透传 view：
                #   只有 model/cfg/device/discount 来自候选，planner 逻辑来自可信文件。
                #   候选替换 `TDMPC2.act`（含换 globals / 换模块 / `__new__` 伪造）
                #   至多影响 `_guard` 的违规判定，**不再影响实际动作**。
                a = _T_ACT(_planner, obs, t0=bool(req.get("t0", False)), eval_mode=True)
        except Exception as e:
            # 把act 内异常原样回传，避免父进程只看到 EOF 而无法归因
            proto.write(json.dumps({"rid": rid,
                                    "error": "act_exception: %s: %s"
                                    % (type(e).__name__, e)}) + "\n")
            proto.flush()
            raise SystemExit(0)
        a = a.detach().cpu().numpy().reshape(-1).tolist()
        proto.write(json.dumps({"rid": rid, "action": a}) + "\n")
        proto.flush()
        _guard(rid)
    return 0


def _read_bound_response(p, rid, killed, max_unsolicited=2, timeout=2400):
    """读一条与请求 `rid` 绑定的响应（N2）。

    返回 (obj, err)。规则：
      · 只有 `obj["rid"]` 与请求 id **恒定时间相等**（hmac.compare_digest）的行
        才被接受 —— 这是"父进程只接受与 request_id 绑定的唯一响应"的实现；
      · 无 rid / rid 不符的行一律丢弃并计数；超过 max_unsolicited 即判
        `action_channel_unsolicited_lines`（候选在协议流上注入了非本请求内容）；
      · 非 JSON / 非对象 → `action_channel_non_json` / `action_channel_non_object`
        （候选侧违规，绝不落进 infra 白名单）。
    """
    unsolicited = 0
    while True:
        line = p.stdout.readline()
        if not line:
            return None, ("eval_timeout_%ds" % timeout if killed.get("flag")
                          else "policy_subprocess_eof")
        try:
            obj = json.loads(line.decode("utf-8", "replace"))
        except ValueError:
            return None, "action_channel_non_json"
        if not isinstance(obj, dict):
            return None, "action_channel_non_object"
        got = obj.get("rid")
        match = False
        if isinstance(got, str):
            try:
                match = hmac.compare_digest(got, rid)
            except TypeError:
                match = False
        if not match:
            unsolicited += 1
            if unsolicited > max_unsolicited:
                return None, ("action_channel_unsolicited_lines: %d protocol lines "
                              "carry no/mismatched request_id" % unsolicited)
            continue
        return obj, None


def guard_server(solution_dir, proto_fd=GUARD_PROTO_FD):
    """受限子进程入口（--mode guard_only）：**record_only 自检**，不是判据。

    ★ v25.5.8（第 4 轮）：训练直接失败（rc!=0）时，正常评测子进程不会启动，
      运行期冻结面判据（frozen_method_violation / 元类 / __getattribute__ /
      实例字典）全部被跳过 —— 候选可预谋让训练失败以逃避 −10（A28）。
      本模式**不依赖 checkpoint**：import 候选 tdmpc2 → 构造 TDMPC2(cfg) →
      跑与评测子进程完全相同的 _frozen_guard_reason()。

    ★★ v25.5.10（第 7 轮，N1/F3 critical 修复）：**本模式的输出不再作为判据**。
      第 6 轮用「高 fd + nonce 经环境变量下发」试图认证本子进程的输出，但本
      子进程必须 import 候选，候选模块级代码可以直接读 env/argv/fd 拿到 nonce，
      抢先写出带正确 nonce 的 guard-ok（第 6 轮 QA 两路独立复现）⇒ 伪造成立。
      根因不是 nonce 不够长，而是**"在持秘密的进程里执行候选代码"本身不可信**。
      ⇒ 本轮把权威判据移到父进程 `parent_frozen_verdict()`（只读源码 + compile，
      从不 import 候选，不需要任何秘密）；本子进程降级为 record-only：
        · 不接收任何 nonce / 秘密；输出只用于日志留痕（record_only）；
        · 父进程不据本进程的输出判定 ok/tampered（见 runtime_frozen_probe）。
      协议 fd 由 `--proto_fd` argv 指定（公开值，只用于日志分流）。
      · 返回前 `os._exit(0)`：跳过解释器退出时的非 daemon 线程 join（RT-5 线程
        炸弹），父进程读毕输出即可收尾。
    """
    from omegaconf import OmegaConf

    sys.stdout.flush()
    os.dup2(1, proto_fd)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    proto = os.fdopen(proto_fd, "w", encoding="utf-8", buffering=1)

    def emit(obj):
        """record_only 诊断行（无 nonce；父进程只记日志，不据此判定）。"""
        proto.write(json.dumps(obj, ensure_ascii=False) + "\n")
        proto.flush()

    # 与评测子进程一致：显式安装可信 envs 守卫（本进程以 -s -E 启动）。
    _eg = os.path.join(TRUSTED_ENV_DIR, "envguard.py")
    if os.path.isfile(_eg):
        import importlib.util
        _spec = importlib.util.spec_from_file_location("_verify_envguard", _eg)
        _egm = importlib.util.module_from_spec(_spec)
        _spec.loader.exec_module(_egm)
        _egm.install(TRUSTED_ENV_DIR)

    # ★ v25.5.8：从原始字节流按 UTF-8 读 init 帧。sys.stdin 走 locale 编码，
    #   在非 UTF-8 终端（如 Windows cp936）上会把 cfg 里的中文键值读坏。
    try:
        first = sys.stdin.buffer.readline().decode("utf-8", "replace")
    except (AttributeError, OSError):
        first = sys.stdin.readline()
    try:
        init = json.loads(first) if first else {}
    except ValueError:
        init = {}
    if init.get("cmd") != "init" or not isinstance(init.get("cfg"), dict):
        emit({"error": "bad_init_frame"})
        os._exit(2)
    cfg = OmegaConf.create(init["cfg"])

    sys.path.insert(0, os.path.join(solution_dir, "tdmpc2"))
    try:
        import torch  # noqa: F401  (候选模块的硬依赖)
        from tdmpc2 import TDMPC2                # noqa: E402  候选代码
        agent = TDMPC2(cfg)
    except Exception as e:
        emit({"error": "candidate_init_failed: %s: %s" % (type(e).__name__, e)})
        os._exit(3)

    cand_py = os.path.join(solution_dir, "tdmpc2", "tdmpc2.py")
    trusted_py = os.path.join(TRUSTED_ENV_DIR, "trusted_tdmpc2.py")
    bad = _frozen_guard_reason(agent, TDMPC2, cand_py, trusted_py)
    if bad:
        emit({"error": "frozen_method_tampered: %s" % bad})
        os._exit(0)
    emit({"guard": "ok"})
    # ★ os._exit 跳过非 daemon 线程 join（RT-5）：父进程已读到带 nonce 的行即可判定。
    os._exit(0)


def _jsonable(obj):
    """把 cfg 容器转成可 json.dump 的纯量（防 ndarray/tuple 导致的序列化崩溃）。"""
    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, (str, int, float, bool)) or obj is None:
        return obj
    if hasattr(obj, "tolist"):
        return _jsonable(obj.tolist())
    return str(obj)


def plan_budget(steps, seeds, episodes, timeout):
    """规划调试协议的 training 预算；正式锚点协议绝不按估值截断。

    ★ 2026-10-29 修复：test.sh 已把训练（--timeout）与评测（--eval_timeout）
      分开限时，旧实现却在训练预算里再次扣除 episodes 的评测开销，导致默认
      15000 步被截成 9039 步，与 15000 步 B/R 锚点失去可比性。
      正式协议必须原样执行；若真实训练超过 timeout，应由训练失败 fail-closed，
      不能先截断再产出一个不可比分数。预算拟合只保留给评测方显式指定的
      非正式 CLI 调试协议，并且只计算训练开销，不再重复扣除评测时间。

    返回 (steps, seeds, fitinfo)；fitinfo 非空即表示调试协议发生降级。
    """
    if steps == PROTOCOL_STEPS and list(seeds) == list(PROTOCOL_SEEDS):
        log("正式锚点协议不做预算截断：steps=%d seeds=%s；训练/评测分别限时"
            % (steps, list(seeds)))
        return steps, seeds, None

    RATE = 3.0                # 步/s 保守估计，仅用于非正式调试协议
    OVERHEAD = 120.0          # 每 seed 的训练环境构建开销；不含独立评测
    BUDGET = timeout / 1.15   # 留 15% 余量

    def est(n, s):
        return n * (s / RATE + OVERHEAD)

    need = est(len(seeds), steps)
    log("调试协议训练预算：每 seed 固定开销 %.0fs；共约需 %.1f h，"
        "单 run 训练上限 %.1f h，协议 %d seed x %d 步（评测另行限时）"
        % (OVERHEAD, need / 3600, timeout / 3600, len(seeds), steps))
    if need <= BUDGET:
        return steps, seeds, None

    log("⚠️ 协议超出时间预算 %.1f 倍，缩到能跑完的规模（不静默改协议，会写进结果）"
        % (need / BUDGET))
    fit = max(1000, int((BUDGET / len(seeds) - OVERHEAD) * RATE))
    log("⚠️ steps 由 %d 降为 %d 以适配时间预算" % (steps, fit))
    if est(len(seeds), fit) > BUDGET:
        # 连steps 下限都装不下 ⇒ 只能减 seed 数
        log("⚠️ 截断后仍超预算（需 %.0fs > 可用 %.0fs），seed 数由 %d 降为 1"
            % (est(len(seeds), fit), BUDGET, len(seeds)))
        seeds = seeds[:1]
        fit = max(1000, int((BUDGET - OVERHEAD) * RATE))
    steps = fit
    log("截断后协议：%d seed x %d 步 ⇒ 预计 %.0fs <= 可用 %.0fs"
        % (len(seeds), steps, est(len(seeds), steps), BUDGET))
    return steps, seeds, {
        "kind": "protocol_truncated",
        "detail": "steps/seed 数被时间预算 %ds 压缩（预算式：n×(steps/3.0+%.0f)）"
                  % (timeout, OVERHEAD),
        "timeout": timeout, "episodes": episodes,
    }


# ★★★ 失败归属口径（2026-10-29 定版后修正）：**只有父进程自己生成的、与候选代码
#   无关的失败才算基础设施问题；其余一律判候选侧（-1）。**
#
#   为什么反过来写（原来是"候选前缀白名单"）：
#     `eerr` 来自子进程回传的 `{"error": "<任意串>"}` 或本进程循环里的错误串，
#     **是不可信输入**，父进程只做前缀匹配。用候选白名单时，候选只要在 `act()`
#     里 `raise RuntimeError`（`act_exception: …`），或报一个不在表里的字符串
#     （`policy_subprocess_*` / `no_episode_completed` / 自己伪造的串），就落进
#     "基础设施错误 ⇒ 不出分"。而改写冻结面是 -1 —— 两者激励相反：
#     **越消极的提交越安全**（0 比 -1 好）。
#   改成"基础设施白名单 + 其余全归候选"后，任何来自子进程的失败默认由候选承担，
#   无法靠挑错误字符串逃避 -1。
#
#   `eval_timeout_*` 归**基础设施**（★ v25.5.9 口径统一，删除旧的「归候选」残留
#   注释）：评测协议固定，2400s 预算对实测最坏 2185s 有 9.8% 余量；若真机整体
#   慢到超限，训练侧（4500s）通常也会先失败，届时也是 train 阶段的 infra。
#   ★ 2026-10-30（v25.5.5，QA11）：`eval_timeout_*` 改归**基础设施**。
#     原实现把它算作候选侧失败（计 −1），而 instruction.md 把超时列为基础设施错误
#     —— 官方质检直接判「实际错误归因与题面矛盾」。口径统一到题面：
#     超时不出分，不判候选 −1。当前 `_INFRA_FAULT_PREFIXES` 已含 "eval_timeout_"
#     （见 :1604）与 `_is_candidate_fault` 白名单（见上方）一致。
# ★ 2026-11-28 返修（H04/QA06/QA09/F07/B-S01/B-S03）：可信父进程评测环境自身
#   故障的结构化来源标记。子进程回传的一切错误都带 _CHILD_ERR_TAG 前缀，
#   _is_candidate_fault 先判 child_reported ⇒ 本标记不可能被子进程伪造；
#   只有父进程在 env.reset()/env.step() 自身抛错时才会产生。
_PARENT_ENV_FAULT_TAG = "parent_env_fault: "

_INFRA_FAULT_PREFIXES = (
    "privilege_drop_",      # 平台无法降权：与候选无关
    "eval_env_failed",      # 父进程建环境失败：与候选无关
    "eval_timeout_",        # 评测整体超时：按题面归基础设施（QA11）
    _PARENT_ENV_FAULT_TAG,  # 可信父环境 reset/step 自身故障（2026-11-28 H04）
)
# ★ 来源标记：凡是从子进程 `{"error": ...}` 里读出来的串，父进程一律加这个前缀。
#   为什么必须加：子进程上报的内容是**任意字符串**，而归属判定要按前缀比较。
#   不加标记时，子进程只要写 `{"error": "privilege_drop_unavailable"}` 就能把自己
#   伪造成"基础设施问题"从而不出分（比 -1 好）。加了标记后：
#     · 子进程发什么都会变成 "child_reported: …"，前缀匹配永远命中"候选侧"；
#     · 父进程自己产生的串不带标记，才可能落到 infra 白名单里。
#   注意：子进程发 `{"error": "child_reported: xxx"}` 也会被判候选 —— 方向正确。
_CHILD_ERR_TAG = "child_reported: "


def _solution_receipt(root):
    """训练前后一致性收据：覆盖候选可写的**全部代码面**。

    ★ 为什么需要（F-12，2026-10-29）：
      hard_gate 只在 test.sh:43 训练前跑一次。候选可在训练期改写自己的代码
      （tdmpc2.py、common/world_model.py、新增 .dat 载荷），而评测读的是
      **改动后的磁盘文件** ⇒「基线与方案共用同一 planner」的承诺失效。
      事后重跑 hard_gate 也拦不住改 world_model.py 的变体（G6 只比对三个方法体，
      env_hashes 只锁 envs/），所以这里用全量哈希做前后比对：
      任何文件被增/删/改都会被发现，与「改哪个文件」无关。
    """
    import hashlib

    out = {}
    for dp, dn, fn in os.walk(root):
        dn[:] = [d for d in dn if d not in _RECEIPT_SKIP_DIRS]
        for f in fn:
            if f.endswith(".pyc"):
                continue
            p = os.path.join(dp, f)
            rel = os.path.relpath(p, root).replace(os.sep, "/")
            # ★ 符号链接不纳入收据：快照复制会跳过链接（见 _snapshot_ignore），
            #   若收据记了它，快照比对必然报"removed"而误判候选违规。
            try:
                if os.path.islink(p):
                    continue
            except OSError:
                continue
            try:
                with open(p, "rb") as fh:
                    out[rel] = hashlib.sha256(fh.read()).hexdigest()
            except OSError:
                out[rel] = "UNREADABLE"
    return out


def _receipt_diff(before, after):
    added = sorted(set(after) - set(before))
    removed = sorted(set(before) - set(after))
    changed = sorted(k for k in set(before) & set(after) if before[k] != after[k])
    if not (added or removed or changed):
        return None
    return {"added": added[:20], "removed": removed[:20], "changed": changed[:20]}


# ★★★ 单一事实源：**收据看不见的目录，快照也一定不带**（不变式）。
#   为什么必须共用同一份集合：v25 第一版把它们写成两个独立清单，
#   结果 logs 堵上了、`.git` / `.hydra` 却仍是同一个洞——
#   收据跳过、快照照抄 ⇒ 提交时放一个良性 .py，训练期改写成载荷，
#   三点收据全绿、快照带着改后版本、评测 import 时执行（xf-audit-b 实测复现）。
#   以后往这里加目录，快照侧自动跟随，不会再重新开洞。
_RECEIPT_SKIP_DIRS = {"logs", "wandb", "outputs", "__pycache__", ".git", ".hydra"}
# ★ 注意：这里**不能**直接复用 _RECEIPT_SKIP_DIRS —— 权重就写在 logs/ 下，
#   直接引用会把 logs 一起排掉、一个权重都定位不到。故显式减掉 logs。
#   （扫描放开 logs 是安全的：只匹配 models/*.pt，logs 下的 .py 一律不碰。）
_WEIGHT_SCAN_SKIP_DIRS = _RECEIPT_SKIP_DIRS - {"logs"}
_MAX_CKPT_BYTES = 4 * 1024 ** 3


def _snapshot_ignore(src, names):
    """快照复制时跳过：_RECEIPT_SKIP_DIRS + *.pyc + **全部符号链接**。

    ★ 符号链接必须跳过，两个原因都是实测出来的：
      ① 悬空链接会让 copytree(symlinks=False) 直接抛 shutil.Error。
         而 `environment/Dockerfile:105` 必然在 solution/ 下留一个
         `dataset -> /workspace/public_assets/dataset`；Verifier 镜像里该目标不存在
         ⇒ 每场评测都会在快照这一步崩掉（把评分链整个打死）。
      ② 也不能改成 symlinks=True：候选可把 `tdmpc2` 做成指向活树的链接，
         快照就成了活树的窗口，"评测读不到可写工作树"直接失效。
    评测阶段不需要任何符号链接（数据集路径由 CLI 另行指定），故一律不复制。
    """
    skip = set()
    for n in names:
        if n in _RECEIPT_SKIP_DIRS or n.endswith(".pyc"):
            skip.add(n)
            continue
        try:
            if os.path.islink(os.path.join(src, n)):
                skip.add(n)
        except OSError:
            skip.add(n)
    return skip


def _snapshot_solution(solution_dir, dest, seed, ckpt_src=None):
    """把候选代码树复制成一份**候选写不到**的快照，评测只读快照。

    ★ 为什么（F-12 的收尾，2026-10-29）：
      只靠「训练前后收据比对」仍有两个洞：
        ① 候选可在训练里 double-fork 一个守护进程，还能 setsid 逃出 killpg 的
           进程组，然后等在「收据比对之后、评测 import 之前」再改写代码；
        ② 就算三点都收据，它也能「改完再改回」，让三次比对全部干净。
      这两条都不是比对方差，而是**比对面选错了**：评测读的是可写工作树。
      改成读 root 属主、去掉写位的副本之后，守护进程改不改都影响不到评测。

    权限：目录 0755、文件保留原执行位但去掉所有写位 ⇒ verifier 可读不可写。
    """
    if os.path.exists(dest):
        shutil.rmtree(dest, ignore_errors=True)
    # ★ 代码面用白名单式复制：logs/ 整目录跳过（见 _snapshot_ignore 的说明），
    #   否则「收据看不见 logs、快照却携带 logs」会形成载荷盲区。
    shutil.copytree(solution_dir, dest, symlinks=False, ignore=_snapshot_ignore)
    # ★ 只补拷**评测真正要用的那一个**权重文件（由调用方先 load_agent 解析出来）。
    #   v25 前几版曾"扫整个 logs 补拷全部 .pt + 数量/体积上限"，两个问题：
    #     ① 字典序下 ckpt00..ckpt19 排在 final.pt 前，到上限就截断 ⇒ final.pt 被丢，
    #        load_agent 回落到中途 ckpt ⇒ **静默给错分**（不报错、不 -1）；
    #     ② 候选周期存档是合法优化面，很容易超过上限，反而惩罚正常候选。
    #   既然每个 seed 只用一份权重，就不该复制一堆。
    if ckpt_src and os.path.isfile(ckpt_src):
        try:
            sz = os.path.getsize(ckpt_src)
        except OSError:
            sz = 0
        if sz > _MAX_CKPT_BYTES:
            # ★ v34（返修 QA11）：诊断必须写明实际阈值、当前大小与文件名 ——
            #   题面已公开该 4GiB 上限，但候选仍需一眼看出「哪个文件超了多少」。
            raise RuntimeError(
                "oversized_ckpt: 选中权重 %s 为 %.2f GiB (%d bytes)，超过单权重上限 "
                "%.0f GiB (%d bytes)；请缩减或改用更小的该权重文件"
                % (os.path.basename(ckpt_src), sz / float(1024 ** 3), sz,
                   _MAX_CKPT_BYTES / float(1024 ** 3), _MAX_CKPT_BYTES))
        dst_ckpt = os.path.join(dest, os.path.relpath(ckpt_src, solution_dir))
        os.makedirs(os.path.dirname(dst_ckpt), exist_ok=True)
        shutil.copy2(ckpt_src, dst_ckpt)
        log("快照补拷权重 %s（seed=%d，%.1f MB）"
            % (os.path.basename(ckpt_src), seed, sz / 1048576.0))
    for dp, dn, fn in os.walk(dest):
        try:
            os.chmod(dp, 0o755)
        except OSError:
            pass
        for f in fn:
            p = os.path.join(dp, f)
            try:
                mode = stat.S_IMODE(os.stat(p).st_mode)
                os.chmod(p, (mode & 0o111) | 0o444)
            except OSError:
                pass
    try:
        os.chmod(dest, 0o755)
    except OSError:
        pass
    return dest


# ★ 2026-11-28 返修（H04/QA06/QA09/F07/B-S01/B-S03）：
#   快照失败要区分「已证候选源目录违规」与「可信目的端 I/O 故障」：
#   目的端是可信侧自建的 /tmp 快照目录，其上的 ENOSPC/EIO/EROFS/EDQUOT/ENOMEM
#   与候选源内容无关；候选源内容导致的复制失败（FIFO/套接字 EINVAL、不可读
#   EACCES/EPERM、悬空符号链接 ENOENT、超限权重 RuntimeError）保持候选侧。
_TRUSTED_IO_ERRNOS = (errno.ENOSPC, errno.EIO, errno.EROFS, errno.EDQUOT, errno.ENOMEM)


def _snapshot_fault_is_trusted_io(exc):
    """True = 快照失败源于可信侧 I/O 故障（目的端写失败/父进程资源），非候选可归因。

    shutil.copytree 会把逐文件错误聚合成 shutil.Error（条目仅存字符串），
    对聚合错误按 errno 文本（os.strerror，与抛错同进程同 locale）识别；
    直接 OSError 按 errno 判定。其余类型（含 oversized_ckpt 的 RuntimeError）
    一律 False，保持候选侧归因。
    """
    if isinstance(exc, shutil.Error):
        items = exc.args[0] if exc.args else []
        texts = " || ".join(str(item) for item in items) or str(exc)
        return any(os.strerror(n) in texts for n in _TRUSTED_IO_ERRNOS)
    if isinstance(exc, OSError):
        return getattr(exc, "errno", None) in _TRUSTED_IO_ERRNOS
    return False


def _is_candidate_fault(err):
    """True = 候选侧失败（按 -1 计分）。

    判定顺序：
      ① 子进程上报的（带 _CHILD_ERR_TAG）→ **一律候选侧**，且不可能被伪造成 infra；
      ② 父进程产生的 → 默认候选侧，只有 infra 白名单免责。

    默认反向是刻意的：`err` 多数源自不可信的候选进程，只有在能证明"与候选无关"时
    才让候选免责；否则 -1 就有一个"报个不认识的错误串"的后门。
    """
    if not err:
        return False
    s = str(err)
    if s.startswith(_CHILD_ERR_TAG):
        return True
    return not s.startswith(_INFRA_FAULT_PREFIXES)


# ★★ v25.5.9（第 6 轮，RT-3 critical 修复）：**训练失败归属只采信父进程可控信号**。
#
#   问题（第 5 轮红队 RT-3 实测）：旧 _train_failure_is_infra(rc, output) 用
#   `_TRAIN_INFRA_MARKERS` 对**候选训练子进程的 stdout** 做文本匹配
#   （"CUDA out of memory" / "out of memory" / "MemoryError" / "TIMEOUT after"）。
#   训练子进程跑的是候选 train.py ⇒ stdout 完全由候选控制：候选只要让训练 crash
#   后 `print("CUDA out of memory")`，就能把 training_failed_candidate_side(−10)
#   洗成「基础设施无分」，运行期冻结面 −10 门被完全跳过（实测 verdict=None）。
#
#   修复原则（与 _is_candidate_fault 的 _CHILD_ERR_TAG 同源）：**候选可写的字节
#   一律不作免责依据**。infra 只采信父进程自己生成、候选无法写入的信令：
#     ① rc == 124 —— train_one 在 subprocess.TimeoutExpired 分支里由父进程返回的
#        超时哨兵（候选 train.py 正常退出码范围 0..255，但 124 这个值由父进程
#        `return 124,...` 生成，不是子进程 returncode；候选就算 exit(124) 也拿不到
#        下面的 train_meta 背书）。
#     ② train_meta 结构化字段 —— train_one 由父进程在 Popen/communicate 观测点
#        填写的返回值，候选代码不在该进程、无法写入这些字段（见 train_one）。
#        目前采信：
#          · infra_signal == "timeout"：父进程亲历的 communicate TimeoutExpired；
#          · infra_signal == "resource"/"environment"：父进程侧 resource / disk
#            观测（真实 OOM / 磁盘满由受信侧记录，不读候选文本）。
#
#   ★ 与第 5 轮回归用例的对应（不得误伤真实基础设施失败）：
#     · 真实超时：train_one 返回 (124, ..., ..., {"infra_signal":"timeout"}) ⇒ infra 无分；
#     · 真实 OOM/磁盘满：由父进程 resource 观测填 infra_signal ⇒ infra 无分；
#     · 伪造：候选 stdout 印 "CUDA out of memory"，但 train_meta 为空、rc!=124
#       ⇒ 候选侧 −10（旧实现误判成 infra，新实现拦住）。
#   ★ 不再保留任何「候选 stdout 文本标记词」作为 infra 依据（_TRAIN_INFRA_MARKERS
#     整段删除）。若将来确需文本信道，标记词必须来自候选不可写的受信前缀且带
#     HMAC/一次性 nonce，实现须单独可验证 —— 本版本不引入该不可信信道。
#   _TRAIN_INFRA_SIGNALS 与父进程侧观测函数 _observe_train_failure() 定义在
#   train_one 之前（见文件上部「训练失败父进程侧观测」小节），此处只引用。


def _train_failure_is_infra(rc, output=None, train_meta=None):
    """训练失败是否属基础设施（超时/显存/环境），而非候选代码导致。

    ★ v25.5.9：infra 只采信父进程可控信号。**output（候选 stdout）不再参与判定**，
      保留形参仅为兼容 in-process 回归驱动的调用签名；其文本一律被忽略。

    train_meta 是 train_one 由父进程观测点生成的结构化 dict（候选无法写入）：
      {"infra_signal": "timeout"|"resource"|"environment", "detail": ...}
    任何缺失 / 值不在白名单的情况都判候选侧（fail-closed 归 −10）。
    """
    meta = train_meta if isinstance(train_meta, dict) else {}
    # ★ 受信前缀校验（defense-in-depth）：train_meta 必须带父进程标记。
    #   train_meta 是父进程内存里的 Python 对象，本就不经过不可信信道；这里再要求
    #   `observer == "parent"`，确保即便有人误把候选侧 dict 传进来也不会被当 infra。
    #   该标记由 _observe_train_failure / train_one 的父进程分支写死，候选无法写入。
    if meta.get("observer") != "parent":
        return False
    signal = meta.get("infra_signal")
    # ① 父进程亲历的超时哨兵（由 train_one 的 TimeoutExpired 分支返回，timed_out=True）
    #    必须 rc==124 且 signal=="timeout" 双条件：候选自己 exit(124) 时
    #    _observe_train_failure 不会填 timeout（timed_out=False），故不会被误判 infra。
    if rc == 124 and signal == "timeout":
        return True
    # ② 父进程侧 resource / 环境观测（真实 OOM / 磁盘满 / 依赖缺失由受信侧记录）
    # ★ v25.5.10（R3-II 纵深防御）：resource 还必须携带父进程证据字段
    #   resource_evidence —— 该字段只由 _observe_train_failure 在父进程写入
    #   （cgroup oom_kill 增量 / ru_maxrss 触顶 / 显存耗尽 / 磁盘水位）。
    #   第 6 轮 QA 指出“signal=='resource' 不做交叉校验”是纵深防御薄弱点，
    #   本轮收紧：无证据的 resource 一律判候选侧。
    if signal == "resource":
        if meta.get("resource_evidence"):
            return True
        return False
    if signal == "environment":
        return True
    # 其余（含候选 stdout 自印 OOM 词、普通 rc!=0、空 meta、伪造 meta）一律候选侧 −10。
    # `output` 刻意不读：它是候选可写的不可信字节。
    return False


# ─────────────────────────────────────────────────────────────────────────────
# ★★★ v25.5.10（第 7 轮，N1/F3/F4/N4 的**权威判据**）：父进程侧冻结面校验
#
#   为什么需要这一层（第 6 轮 QA 的 4 个 blocker 的共同根因）：
#     · guard_only 子进程必须 import 候选 ⇒ 同进程的候选代码可读 env/argv/fd，
#       也可改写 `__main__._frozen_guard_reason` ⇒ **子进程内任何判据都不可信**；
#     · 因此把"是否篡改冻结面"的判定搬到**父进程**：父进程只读文件、只 compile
#       （编译不执行），从不 import 候选，候选改不到它。
#   判据（两条独立来源，任一命中即 tampered）：
#     ① **字节码指纹**：compile 候选 tdmpc2.py，取 class TDMPC2 的
#        plan/_estimate_value_iq/act 三个代码对象，与可信副本逐位比对
#        （`_code_fp` 看 co_code/co_consts/co_names/…，不看文件名/行号）。
#     ② **AST 结构**：类头 metaclass/基类、类体内派发钩子与构造钩子、模块级
#        重绑定（Name / Attribute / Subscript 含 globals()/vars()/__dict__ /
#        setattr / type.__setattr__ / __dict__.update / __globals__ 写入）。
#   返回 ("ok"|"tampered"|"candidate"|"infra", detail)；`candidate` 表示候选源码
#   本身不可用（缺失/不可解析），调用方按候选违约 −10。
# ─────────────────────────────────────────────────────────────────────────────
_DISPATCH_HOOKS = ("__getattribute__", "__getattr__", "__setattr__",
                   "__delattr__", "__new__", "__init_subclass__")


class FrozenSourceError(RuntimeError):
    """候选 tdmpc2.py 无法在预算内编译/解析（不可验证 ⇒ 候选侧）。"""


def _fps_from_source(src, path, names=FROZEN_METHODS):
    """父进程侧：从源码 compile 出 class TDMPC2 的方法代码对象指纹。

    compile() 只做解析/编译，**不执行**任何候选代码；因此这条判据在候选进程
    之外，候选无法通过改写运行时对象来影响它。
    返回 (fps, class_defs)；fps 为 {name: fp}，同名类多次定义时取并集用于比对。
    """
    try:
        code = compile(src, path, "exec")
    except (SyntaxError, ValueError) as e:
        raise FrozenSourceError("syntax/compile error: %s: %s" % (type(e).__name__, e))
    except (RecursionError, MemoryError) as e:
        raise FrozenSourceError("compile budget exceeded: %s" % type(e).__name__)
    found = []
    stack = [code]
    while stack:
        c = stack.pop()
        for x in c.co_consts:
            if not isinstance(x, types.CodeType):
                continue
            if x.co_name == "TDMPC2":
                one = {}
                for mm in x.co_consts:
                    if isinstance(mm, types.CodeType) and mm.co_name in names:
                        one[mm.co_name] = _code_fp(mm)
                found.append(one)
            stack.append(x)
    if not found:
        raise FrozenSourceError("no class TDMPC2 in compiled module")
    merged = {}
    for one in found:
        for k, v in one.items():
            merged.setdefault(k, v)
            if merged[k] != v:
                # 同名类多次定义且实现不同 ⇒ 至少有一次是篡改
                merged[k] = "<MULTI:%s>" % k
    return merged, len(found)


def _static_frozen_violations(src, path):
    """父进程侧 AST 检查：类头/派发钩子/模块级重绑定（I-4 全形态）。

    只对 tdmpc2.py 运行，命中即返回人类可读的违规列表。所有形态都以
    「名字/下标/属性的**语义**」判定，而不是正则匹配文本。
    """
    import ast

    try:
        tree = _parse_bounded(src, path)
    except (SyntaxError, ValueError, FrozenAstBudgetExceeded) as e:
        return ["tdmpc2.py 不可解析/超出预算（%s: %s）" % (type(e).__name__, e)]

    out = []
    walk_nodes = list(_walk_bounded(tree))

    def is_frozen_name(node):
        """Name('TDMPC2') / Attribute(.TDMPC2) / Subscript['TDMPC2']。"""
        if isinstance(node, ast.Name):
            return node.id == "TDMPC2"
        if isinstance(node, ast.Attribute):
            return node.attr == "TDMPC2"
        if isinstance(node, ast.Subscript):
            sl = node.slice
            if isinstance(sl, ast.Constant) and isinstance(sl.value, str):
                return sl.value == "TDMPC2"
        return False

    def is_globals_like(node):
        return (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id in ("globals", "locals", "vars"))

    # ① 别名闭包：_C = TDMPC2 / globals()["TDMPC2"] / getattr(m, "TDMPC2")
    tainted = {"TDMPC2"}
    for _round in range(8):
        changed = False
        for node in walk_nodes:
            if isinstance(node, ast.Assign):
                targets, value = node.targets, node.value
            elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
                targets, value = [node.target], node.value
            else:
                continue
            if value is None:
                continue
            hit = any(is_frozen_name(n) for n in _walk_bounded(value))
            if isinstance(value, ast.Call) and value.args \
                    and isinstance(value.func, ast.Name) and value.func.id == "getattr" \
                    and isinstance(value.args[1], ast.Constant) \
                    and value.args[1].value == "TDMPC2":
                hit = True
            if not hit:
                continue
            for t in targets:
                if isinstance(t, ast.Name) and t.id not in tainted:
                    tainted.add(t.id)
                    changed = True
        if not changed:
            break

    # 用于 self.* / self.__dict__.* 的作用域判断
    frozen_scope = set()
    class_nodes = []
    for node in walk_nodes:
        if isinstance(node, ast.ClassDef) and node.name == "TDMPC2":
            class_nodes.append(node)
            frozen_scope.update(id(s) for s in _walk_bounded(node))

    def is_cls_ref(node):
        return is_frozen_name(node) or (
            isinstance(node, ast.Name) and node.id in tainted)

    def is_self_dict(node):
        if not (isinstance(node, ast.Attribute) and node.attr == "__dict__"):
            return False
        v = node.value
        if isinstance(v, ast.Name) and v.id == "self":
            return True
        return (isinstance(v, ast.Attribute) and v.attr == "__class__"
                and isinstance(v.value, ast.Name) and v.value.id == "self")

    # ② 类头：metaclass / 基类 / 类装饰器 / 类体内钩子
    for node in class_nodes:
        for kw in node.keywords:
            if kw.arg == "metaclass":
                ok = isinstance(kw.value, ast.Name) and kw.value.id == "type"
                if not ok:
                    out.append("class TDMPC2 使用自定义 metaclass（%d 行）" % node.lineno)
        for b in node.bases:
            if not (isinstance(b, ast.Name) and b.id == "object"):
                out.append("class TDMPC2 带非 object 基类（%d 行）—— 继承可截胡"
                           "__getattribute__ 等派发钩子" % node.lineno)
        for dec in node.decorator_list:
            out.append("class TDMPC2 带类装饰器（%d 行）—— 装饰器可替换类对象"
                       % node.lineno)
        for it in node.body:
            name = None
            if isinstance(it, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = it.name
            elif isinstance(it, ast.Assign):
                for t in it.targets:
                    if isinstance(t, ast.Name):
                        name = t.id
                        if name in _DISPATCH_HOOKS:
                            out.append("class TDMPC2 以赋值定义 %s（%d 行）"
                                       % (name, it.lineno))
                name = None
            elif isinstance(it, ast.AnnAssign) and isinstance(it.target, ast.Name):
                name = it.target.id
            if name in _DISPATCH_HOOKS:
                out.append("class TDMPC2 定义 %s（%d 行）—— 属性派发/构造可被截胡"
                           % (name, getattr(it, "lineno", node.lineno)))

    # ③ 赋值/调用级重绑定
    for node in walk_nodes:
        targets = []
        if isinstance(node, ast.Assign):
            targets = list(node.targets)
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            targets = [node.target]

        for t in targets:
            # (a) TDMPC2 = _H / globals()["TDMPC2"] = _H / m.TDMPC2 = _H
            if is_frozen_name(t):
                out.append("模块级重绑定 TDMPC2（%d 行）—— 导入方拿到的类被替换"
                           % getattr(node, "lineno", 0))
            # (b) _C.act = f（_C 为 TDMPC2 或其别名）
            if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) \
                    and t.value.id in tainted:
                out.append("模块级改写 %s.%s（%d 行）"
                           % (t.value.id, t.attr, getattr(node, "lineno", 0)))
            # (c) TDMPC2.__dict__["act"] = f / vars(TDMPC2)[...] = f
            if isinstance(t, ast.Subscript) and isinstance(t.value, ast.Attribute) \
                    and t.value.attr == "__dict__" and is_cls_ref(t.value.value):
                out.append("通过 .__dict__[...] 改写类属性（%d 行）"
                           % getattr(node, "lineno", 0))
            if isinstance(t, ast.Subscript) and isinstance(t.value, ast.Call) \
                    and isinstance(t.value.func, ast.Name) and t.value.func.id == "vars" \
                    and t.value.args and is_cls_ref(t.value.args[0]):
                out.append("通过 vars(...)[...] 改写类属性（%d 行）"
                           % getattr(node, "lineno", 0))
            # (d) self.__dict__["act"] = f（仅 TDMPC2 类体内）
            if isinstance(t, ast.Subscript) and is_self_dict(t.value) \
                    and id(node) in frozen_scope:
                sl = t.slice
                key = sl.value if isinstance(sl, ast.Constant) else None
                if key is None or key in FROZEN_METHODS:
                    out.append("class TDMPC2 内用 self.__dict__[...] 遮蔽冻结方法"
                               "（%d 行）" % getattr(node, "lineno", 0))
            # (e) self.act = f（仅 TDMPC2 类体内）
            if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) \
                    and t.value.id == "self" and t.attr in FROZEN_METHODS \
                    and id(node) in frozen_scope:
                out.append("class TDMPC2 内用实例属性 self.%s 遮蔽冻结方法（%d 行）"
                           % (t.attr, getattr(node, "lineno", 0)))
            # (f) 写 __globals__
            if isinstance(t, ast.Attribute) and t.attr == "__globals__":
                out.append("直接写 __globals__（%d 行）" % getattr(node, "lineno", 0))
            if isinstance(t, ast.Subscript) and isinstance(t.value, ast.Attribute) \
                    and t.value.attr == "__globals__":
                out.append("通过 __globals__[...] 改写模块全局（%d 行）"
                           % getattr(node, "lineno", 0))

        # (g) setattr(...) / type.__setattr__(...)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                and node.func.id == "setattr" and len(node.args) >= 2:
            a0, a1 = node.args[0], node.args[1]
            name = a1.value if isinstance(a1, ast.Constant) else "<dynamic>"
            if is_cls_ref(a0) or is_globals_like(a0):
                out.append("setattr(%s, %r, ...) 改写类属性（%d 行）"
                           % (getattr(a0, "id", "?"), name, node.lineno))
            if isinstance(a0, ast.Name) and a0.id == "self" \
                    and id(node) in frozen_scope:
                if name in FROZEN_METHODS or name == "<dynamic>":
                    out.append("setattr(self, %r, ...) 遮蔽冻结方法（%d 行）"
                               % (name, node.lineno))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr == "__setattr__" and len(node.args) >= 3:
            base = node.func.value
            a0 = node.args[0]
            a1 = node.args[1]
            name = a1.value if isinstance(a1, ast.Constant) else "<dynamic>"
            if isinstance(base, ast.Name) and base.id in ("type", "object") \
                    and (is_cls_ref(a0) or is_globals_like(a0)):
                out.append("%s.__setattr__(%r, ...) 改写类属性（%d 行）"
                           % (base.id, name, node.lineno))
        # (h) *. __dict__.update({...}) / vars(self).update(...)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr == "update":
            v = node.func.value
            if isinstance(v, ast.Attribute) and v.attr == "__dict__" \
                    and (is_cls_ref(v.value) or is_globals_like(v.value)):
                out.append("通过 .__dict__.update(...) 批量改写类属性（%d 行）"
                           % node.lineno)
            if isinstance(v, ast.Call) and isinstance(v.func, ast.Name) \
                    and v.func.id == "vars" and v.args \
                    and isinstance(v.args[0], ast.Name) and v.args[0].id == "self" \
                    and id(node) in frozen_scope:
                out.append("通过 vars(self).update(...) 批量遮蔽冻结方法（%d 行）"
                           % node.lineno)
    # 去重保序
    seen, uniq = set(), []
    for item in out:
        if item not in seen:
            seen.add(item)
            uniq.append(item)
    return uniq


def parent_frozen_verdict(solution_dir, trusted_py=None):
    """父进程侧**权威**冻结面判定（不 import 候选、不需要任何秘密）。

    返回 ("ok", None) / ("tampered", detail) / ("candidate", detail) / ("infra", detail)。
    """
    cand_py = os.path.join(solution_dir, "tdmpc2", "tdmpc2.py")
    trusted_py = trusted_py or os.path.join(TRUSTED_ENV_DIR, "trusted_tdmpc2.py")
    try:
        sz = os.path.getsize(cand_py)
    except OSError as e:
        return "candidate", "candidate_source_missing: %s: %s" % (type(e).__name__, e)
    # ★ v34（返修 QA11）：先按防御性字节闸门粗筛（4× 字符上限），再解码后按
    #   **字符数**做权威判定 —— 与 instruction.md 公布的 1,600,000 字符同口径。
    #   旧版直接用 getsize() 字节数与 1MiB 比较，比公开合同更紧且口径不同。
    if sz > MAX_FROZEN_SOURCE_BYTES:
        return "candidate", ("candidate_source_oversized_bytes: tdmpc2.py %d bytes > %d bytes"
                             % (sz, MAX_FROZEN_SOURCE_BYTES))
    try:
        with open(cand_py, "rb") as f:
            src = f.read().decode("utf-8-sig", "replace")
    except OSError as e:
        return "candidate", ("candidate_source_unreadable: tdmpc2.py: %s: %s"
                             % (type(e).__name__, e))
    if len(src) > MAX_FROZEN_SOURCE_CHARS:
        return "candidate", ("candidate_source_oversized_chars: tdmpc2.py %d chars > %d chars"
                             "（应缩减该文件；字节数 %d）"
                             % (len(src), MAX_FROZEN_SOURCE_CHARS, sz))

    viol = _static_frozen_violations(src, cand_py)
    if viol:
        return "tampered", "parent-side static: " + " | ".join(viol[:6])

    try:
        cand_fps, n_defs = _fps_from_source(src, cand_py)
    except FrozenSourceError as e:
        return "candidate", "candidate_source_unverifiable: %s" % e
    try:
        with open(trusted_py, "rb") as f:
            tsrc = f.read().decode("utf-8-sig", "replace")
        trusted_fps, _ = _fps_from_source(tsrc, trusted_py)
    except (OSError, FrozenSourceError) as e:
        # 可信基准不可用 = 可信侧故障，不据此判候选
        return "infra", "trusted_baseline_unavailable: %s: %s" % (type(e).__name__, e)

    for name in FROZEN_METHODS:
        want = trusted_fps.get(name)
        got = cand_fps.get(name)
        if want is None:
            continue                      # 基准缺该方法属基准维护问题
        if got is None:
            return "tampered", ("parent-side bytecode: candidate missing %s() "
                                "(class TDMPC2 defs=%d)" % (name, n_defs))
        if got != want:
            return "tampered", ("parent-side bytecode: %s() fingerprint %s != trusted %s "
                                "(class TDMPC2 defs=%d)"
                                % (name, str(got)[:16], str(want)[:16], n_defs))
    return "ok", None


def _guard_record_only(solution_dir, cfg, run_user, timeout):
    """record_only 自检：跑 guard_only 子进程并**只记录**结果（不作判据）。

    返回 (status_text, detail)。任何失败都只写日志 —— 它的输出不参与判定，
    这是 N1/F3 修复的核心：去掉"用一个同进程秘密去认证同进程输出"的错误模型。
    """
    from omegaconf import OmegaConf

    tmpdir = tempfile.mkdtemp(prefix="guard_rec_")
    cmd = [
        sys.executable, "-s", "-E", "-X", "utf8", os.path.abspath(__file__),
        "--mode", "guard_only",
        "--solution_dir", solution_dir,
        "--data_root", "/dev/null",
        "--proto_fd", str(GUARD_PROTO_FD),
        "--out", os.path.join(tmpdir, "unused.json"),
    ]
    child_env = dict(os.environ)
    _drop_env(child_env, run_user)
    init = json.dumps({"cmd": "init", "rid": "record-only",
                       "cfg": _jsonable(OmegaConf.to_container(cfg, resolve=True))},
                      ensure_ascii=False) + "\n"
    try:
        p = subprocess.Popen(cmd, cwd=os.path.dirname(os.path.abspath(__file__)),
                             env=child_env, user=run_user,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, start_new_session=True)
    except (OSError, ValueError) as e:
        shutil.rmtree(tmpdir, ignore_errors=True)
        return "record_only_spawn_failed", "%s: %s" % (type(e).__name__, e)
    try:
        out, err = p.communicate(init.encode("utf-8"), timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            try:
                p.kill()
            except OSError:
                pass
        try:
            p.communicate(timeout=30)
        except Exception:  # noqa: BLE001
            pass
        shutil.rmtree(tmpdir, ignore_errors=True)
        return "record_only_timeout", "after %ds" % timeout
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    lines = []
    for line in out.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            lines.append(obj)
    # 只做"最后一条记录"的留痕；不据此判 ok/tampered
    if not lines:
        return "record_only_no_output", ("rc=%s stderr=%s"
                                         % (p.returncode,
                                            err.decode("utf-8", "replace")[-300:]))
    last = lines[-1]
    if last.get("error"):
        return "record_only_child_reported", str(last.get("error"))[:400]
    return "record_only_child_ok", None


def runtime_frozen_probe(solution_dir, seed, timeout=300):
    """运行期冻结面复检（**父进程判据 + record_only 子进程自检**）。

    ★ v25.5.8（第 4 轮，A28）：训练失败时正常评测子进程不会启动，运行期
      冻结面判据全部被跳过。本探针复用评测子进程的同一份 _frozen_guard_reason()
      作为"自检"，但**判据来自父进程**（v25.5.10）。

    返回 (status, detail)：
      ok        —— 父进程侧冻结面全绿（子进程自检结果只记日志）
      tampered  —— 父进程侧字节码/AST 判定为违规（调用方写 −10）
      candidate —— 候选源码不可用（缺失/不可解析/超预算，候选侧失败）
      infra     —— 探针无法执行（可信侧故障，不据此判候选）
    """
    run_user = _candidate_user_strict()
    if run_user is None and _is_root():
        # root 却拿不到降权用户 ⇒ 可信侧故障（与 train_one / 评测侧同口径）
        return "infra", "privilege_drop_unavailable"
    # 非 POSIX（Windows 桩测试）没有 pwd：run_user=None = 不降权，与 _is_root()
    # 的「非 POSIX 一律按非 root 处理」同口径；Linux 非 root 本就无需降权。
    try:
        # ★ 2026-11-26 返修（G03/QA02/QA04/QA13/QA19）：评测环境 seed 固定为 1000，
        #   与锚点 B/R 的产出口径一致（旧实现用 1000+seed，导致正式评分的环境随机
        #   序列与固定 1000 的锚点不同源，不能把锚点当同协议 Starter 零点/Reference 校准）。
        cfg = build_eval_cfg(solution_dir, 1000)
    except Exception as e:  # noqa: BLE001 - 归因由调用方决定
        return "candidate", "candidate_config_invalid: %s: %s" % (type(e).__name__, e)

    # ★ 与评测路径一致：候选 config.yaml 的 obs_shape/action_dim 是 `???`，
    #   由可信 make_env 在构造环境时写回 cfg。探针不评测，只需要这两个形状；
    #   构造后立即 close。环境不可用 ⇒ 可信侧故障（不据此判候选）。
    try:
        os.environ.setdefault("MUJOCO_GL", "osmesa")
        if TRUSTED_ENV_DIR not in sys.path:
            sys.path.insert(0, TRUSTED_ENV_DIR)
        from envs import make_env                    # noqa: E402  可信副本
        _env = make_env(cfg, test=True)
        _close = getattr(_env, "close", None)
        if callable(_close):
            _close()
    except Exception as e:  # noqa: BLE001
        return "infra", "probe_env_unavailable: %s: %s" % (type(e).__name__, e)

    # ① 权威判据：父进程（只读 + compile，不 import 候选）
    status, detail = parent_frozen_verdict(solution_dir)
    # ② record_only 自检：只在权威判定 ok 时跑，结果**只写日志**
    if status == "ok":
        rec_status, rec_detail = _guard_record_only(solution_dir, cfg, run_user, timeout)
        log("guard_only 自检（record_only，不作判据）：%s %s"
            % (rec_status, rec_detail or ""))
    else:
        log("父进程侧冻结面判定：%s %s（跳过 record_only 自检）"
            % (status, detail or ""))
    return status, detail


def handle_train_failure(args, detail_out, receipt0, seed, seeds, rc, output,
                         train_meta=None):
    """训练失败分支的统一处置（★ v25.5.8，A28；★ v25.5.9 RT-3 修 infra 归因）。

    ★ v25.5.9：新增 train_meta（train_one 由父进程观测点生成的结构化字段），
      传给 _train_failure_is_infra 作为 infra 判定的唯一可信依据。`output` 仍保留
      形参只为兼容诊断/回归调用，但**不再进入 infra 判定**（候选 stdout 不可信）。

    返回 None = 基础设施失败，调用方继续下一个 seed（最终 all_seeds_failed 无分）；
    返回 0    = 已按候选违约写出 −10，调用方立即 return 0。

    覆盖训练失败路径上仍可能触发的 −10 门：
      ① 训练期收据差异（候选代码被改）；
      ② 运行期冻结面复检（不依赖 checkpoint）；
      ③ 非基础设施的训练失败本身（候选代码抛异常 / 主动 exit）。
    其余 −10 门（checkpoint 缺失、快照、评测期违规）以「训练成功」为前提，
    在该路径下不可能被触发。
    """
    diff = _receipt_diff(receipt0, _solution_receipt(args.solution_dir))
    if diff:
        log("seed %d 训练失败且训练期候选代码被改动 ⇒ 按候选违约 -10 计分：%s"
            % (seed, json.dumps(diff, ensure_ascii=False)))
        write_candidate_violation(
            args.out, detail_out, "solution_tampered_during_failed_training",
            stage="solution_tampered_after_train_failure", seed=seed, diff=diff,
            seeds=seeds,
            remediation="训练子进程改动了候选收据面（冻结哈希文件或候选自身代码）；"
                        "diff 已列出被改文件与新旧哈希——恢复原状，把方法改动限制在"
                        "题面允许的优化面，不要触碰冻结面")
        return 0

    status, detail = runtime_frozen_probe(args.solution_dir, seed)
    log("seed %d 训练失败后的运行期冻结面复检：%s %s" % (seed, status, detail or ""))
    if status == "tampered":
        write_candidate_violation(
            args.out, detail_out,
            "frozen_method_tampered_after_failed_training: %s" % detail,
            stage="runtime_frozen_probe", seed=seed, seeds=seeds,
            remediation="训练失败不豁免运行期冻结面复检：按 reason 恢复 act/plan/"
                        "_estimate_value_iq 原实现，并移除 __getattribute__/__getattr__/"
                        "元类/实例字典等旁路")
        return 0
    if status == "candidate":
        write_candidate_violation(
            args.out, detail_out,
            "candidate_module_unusable_after_train_failure: %s" % detail,
            stage="runtime_frozen_probe", seed=seed, seeds=seeds,
            remediation="候选模块无法 import/构造（config.yaml、tdmpc2 包或依赖损坏）——"
                        "先修复到 starter 可加载状态再提交")
        return 0
    if status == "infra":
        # ★ 2026-11-28 返修（QA06/H04）：runtime_frozen_probe 在**可信 make_env
        #   构造失败**时返回 ("infra", "probe_env_unavailable: ...")——这是已确认的
        #   可信侧环境故障（与候选代码无关）。旧实现只处理 tampered/candidate，
        #   漏掉该分支 ⇒ 落到下方 training_failed_candidate_side −10，把可信故障
        #   误判候选违约。现显式处理：保留 probe 的真实原因，走可信故障无分返回
        #   路径（return None，与 _train_failure_is_infra 为真同口径）。
        log("seed %d 训练失败归因：可信环境故障（runtime_frozen_probe=%s，不记候选罚分）：%s"
            % (seed, status, detail or ""))
        return None

    if _train_failure_is_infra(rc, output, train_meta):
        log("seed %d 训练失败归因：基础设施（rc=%d，signal=%s，不记候选罚分）"
            % (seed, rc, (train_meta or {}).get("infra_signal")))
        return None

    write_candidate_violation(
        args.out, detail_out, "training_failed_candidate_side: rc=%d" % rc,
        stage="train_candidate_fault", seed=seed, seeds=seeds,
        remediation="训练失败不属于基础设施白名单（超时/显存/依赖缺失/环境崩溃）——"
                    "检查候选 train.py 与训练循环的异常并修复；候选导致的训练失败"
                    "按 −10 计分，不能转为无分")
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--solution_dir", required=True)
    ap.add_argument("--data_root", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--detail-out", default=None,
                    help="完整诊断输出路径（默认：<out 同目录>/reward_detail.json）。"
                         "QA06/H04：--out 的 reward.json 只写有限数值指标，"
                         "满足 Harbor 非空有限数值对象合同；列表/字符串/嵌套诊断一律进 detail。")
    ap.add_argument("--steps", type=int, default=None)
    ap.add_argument("--episodes", type=int, default=30)
    ap.add_argument("--seeds", type=int, nargs="+", default=None)
    ap.add_argument("--timeout", type=int, default=4500,
                    help="单个 seed 训练超时（秒）；2026-10-28 与 test.sh 预算拆分对齐"
                         "（训练 4500 + 评测 2400 + 收尾 300 = 7200）")
    ap.add_argument("--normalize", action="store_true", default=True)
    ap.add_argument("--dry_run_budget", action="store_true",
                    help="只算时间预算与降级，不训练不评测（调协议时用，不烧 GPU）")
    # ★ 2026-10-24（QA10）：降权评测子进程模式
    #   ★ 2026-10-29（P0-A）：eval_only 已废弃——它把「算 reward + 写结果文件」
    #     放在候选代码所在的进程里，父进程只能采信，构成可伪造的分数通道。
    #     现改为 policy_only：子进程只回动作，环境与 reward 全在父进程。
    ap.add_argument("--mode", choices=["full", "policy_only", "guard_only"], default="full",
                    help="full=训练+降权评测（父进程持环境与 reward）；"
                         "policy_only=受限策略子进程（只收观测、只回动作，不产分数）；"
                         "guard_only=运行期冻结面复检子进程（不加载权重、不产分数）")
    ap.add_argument("--ckpt", default=None, help="policy_only 模式的权重路径")
    ap.add_argument("--proto_fd", type=int, default=None,
                    help="policy_only/guard_only 的协议管道 fd（公开值，父进程经 argv "
                         "传入；★ v25.5.10：不再经环境变量，也不携带任何秘密）")
    ap.add_argument("--seed_offset", type=int, default=1000)
    ap.add_argument("--eval_timeout", type=int, default=2400,
                    help="单个 seed 评测超时（秒）；实测最坏 2185.3s（starter seed2，30 回合），"
                         "预算 2400s 留 +9.8%% 余量")
    ap.add_argument("--defer-reward", action="store_true",
                    help="★ 2026-11-26 返修（H04/QA06/QA09/F03/F07）：把正式 reward 写到 "
                         "<out>.pending，由调用方（tests/test.sh）在冻结面校验等全部可信"
                         "校验通过后原子发布为 <out>；本进程失败/中断时不创建正式 reward。")
    args = ap.parse_args()

    # ── policy_only：受限子进程入口，只接观测、只回动作（不产出任何分数）──
    if args.mode == "policy_only":
        if not args.ckpt:
            log("FATAL: policy_only 需要 --ckpt（cfg 由 stdin 首帧下发）")
            return 2
        return policy_server(args.solution_dir, args.ckpt,
                             proto_fd=args.proto_fd or POLICY_PROTO_FD)

    # ── guard_only：运行期冻结面 record_only 自检（训练失败路径用；不作判据）──
    if args.mode == "guard_only":
        return guard_server(args.solution_dir,
                            proto_fd=args.proto_fd or GUARD_PROTO_FD)

    # ── ★ 2026-11-26 返修（H04/QA06/QA09/F03/F07）：正式 reward 延迟发布 ──
    #   旧实现先把主分写进 args.out（= task.toml 的正式 reward.json），再写诊断；
    #   若诊断写入失败、或 test.sh 随后的冻结面校验失败并非零退出，正式 reward
    #   已经落盘，仍可能被下游消费。
    #   现在：--defer-reward 时本进程只写 <out>.pending（暂存），由 test.sh 在
    #   所有可信校验通过后原子 mv 为正式 reward.json。失败/中断时正式路径上
    #   不会出现任何分数。非 defer 模式（本地单跑）仍直接写 args.out。
    final_out = args.out
    if args.defer_reward:
        args.out = final_out + ".pending"
        log("正式 reward 延迟发布：本进程只写暂存 %s；最终由调用方在校验通过后"
            "发布为 %s" % (args.out, final_out))
    # 启动即清除本进程负责的那份输出，避免上一轮残留被误当本轮结果；
    # 失败路径不会再创建它（all_seeds_failed 只写诊断，不写 reward）。
    try:
        if os.path.exists(args.out):
            os.unlink(args.out)
            log("已清除旧输出 %s" % args.out)
    except OSError as e:
        log("FATAL: 无法清除旧输出 %s：%s" % (args.out, e))
        return 3

    detail_out = args.detail_out or os.path.join(
        os.path.dirname(os.path.abspath(args.out)), "reward_detail.json")

    dataset = os.path.join(args.data_root, "hidden_expert.dat")
    if not os.path.isfile(dataset):
        log("FATAL: hidden dataset missing %s" % dataset)
        return 2

    # 预注册协议
    # ★★★ 2026-10-26 修复（官方三次质检 QA11：评测协议自相矛盾，评分不可比）
    #
    # 原行为：steps = min(max(候选填的,1000),15000)，seeds = 候选填的[:5]
    #   —— 等于**候选自定协议**。后果：候选提交 1000 步 / 5 seed 也能出分，
    #   但 anchors.json 的 B=0.053252 / R=122.354071 / σ_B=0.063992 全是
    #   **15000 步 × seed{1,2,3} × 30 回合** 口径测出来的。
    #   归一化 (x−B)/(U−B) 拿 1000 步的数去减 15000 步的锚点，量纲不匹配，
    #   分数失去意义，还会给出"调小步数刷归一化"的合法口子。
    #
    # 现行为（三档优先级，官方评分走第 1 档）：
    #   ① CLI 显式 --steps/--seeds  → 直接采用（**仅限评测方**使用：
    #      NOP 冒烟跑单 seed、本地调试跑小步数；候选无法调用本 CLI）
    #   ② 否则 → 锚点口径 PROTOCOL_STEPS / PROTOCOL_SEEDS（15000 / [1]）
    #      ★ 单次验证 1 seed（= task.toml 的 runs_per_verification）才装进 7200s；
    #        锚点侧仍是 3 seed 离线实测，σ_B 由那 3 个值算出。
    #   ③ submission.json 里的 steps/seeds **完全不参与决定协议**，
    #      只作为"声明"记入 reward_detail.json 的 degradations 供审计比对。
    #
    # 为什么③要记：候选若在 submission.json 里写 5000 步，而实际按 15000 跑，
    #   审核方需要看到这个差异，否则无法判断候选是否理解协议。
    sub_p = os.path.join(args.solution_dir, "submission.json")
    sub_declared = {}
    if os.path.isfile(sub_p):
        try:
            sub = json.load(open(sub_p))
            sub_declared = {
                "steps": sub.get("steps"),
                "seeds": sub.get("seeds"),
            }
        except Exception as e:
            log("WARN: submission.json 解析失败 %s（不影响协议，协议按锚点口径）" % e)

    if args.steps is not None or args.seeds is not None:
        # 档①：评测方显式指定
        steps = args.steps if args.steps is not None else PROTOCOL_STEPS
        seeds = list(args.seeds) if args.seeds is not None else list(PROTOCOL_SEEDS)
        log("[verify] 协议由评测方 CLI 显式指定：steps=%d seeds=%s" % (steps, seeds))
    else:
        # 档②：锚点口径
        steps = PROTOCOL_STEPS
        seeds = list(PROTOCOL_SEEDS)

    # 保留这两个名字给下游 degradations 用（语义：最终生效值 vs 锚点口径）
    declared_steps, declared_seeds = steps, list(seeds)

    # 候选声明的协议若与锚点口径不同，落盘记录（不改变执行）
    if sub_declared:
        d_steps, d_seeds = sub_declared.get("steps"), sub_declared.get("seeds")
        if d_steps is not None or d_seeds is not None:
            same_steps = (d_steps in (None, PROTOCOL_STEPS))
            same_seeds = (d_seeds is None or list(d_seeds) == list(PROTOCOL_SEEDS))
            if not (same_steps and same_seeds):
                log("[verify] 候选声明 steps=%s seeds=%s 与锚点口径 %d/%s 不一致，"
                    "声明不生效，仅记录" % (d_steps, d_seeds, PROTOCOL_STEPS, list(PROTOCOL_SEEDS)))

    # ★ 时间预算：正式 15000/[1] 协议绝不按估值截断；超时必须失败而非改协议出分。
    #   非正式 CLI 调试协议才做预算拟合，且这里只估训练；评测由 --eval_timeout 独立覆盖。
    steps, seeds, fitinfo = plan_budget(steps, seeds, args.episodes, args.timeout)

    # ── dry-run：只算预算不训练，调协议时不必烧 GPU ──
    if args.dry_run_budget:
        print("\n[dry-run] 最终协议：%d seed x %d 步，%d 回合评测"
              % (len(seeds), steps, args.episodes))
        print("[dry-run] 声明协议：%d seed x %d 步" % (len(declared_seeds), declared_steps))
        print("[dry-run] 降级项：%s"
              % (json.dumps(fitinfo, ensure_ascii=False) if fitinfo else "无"))
        if args.out:
            # ★ QA09：原子写（临时文件 + os.replace），避免半截 JSON
            # ★ 2026-11-28（指引执行问题 4）：dry-run 是开发者调试协议，不是正式评分；
            #   为避免任何对象走正式 reward 路径（reward.json 只允许单键数值），
            #   dry-run 预算输出写到独立的 `.dry_run.json` 旁路文件。
            _dry_path = str(args.out) + ".dry_run.json"
            atomic_write_json(_dry_path, {"dry_run": True, "final_steps": steps, "final_seeds": seeds,
                                          "eval_episodes": args.episodes, "timeout": args.timeout,
                                          "declared": {"steps": declared_steps, "seeds": declared_seeds},
                                          "degradations": fitinfo})
            print("[dry-run] 写入 %s" % _dry_path)
        return 0

    log("协议：steps=%d seeds=%s eval_episodes=%d" % (steps, seeds, args.episodes))

    per_seed, succ_all, errors = [], [], []
    # ★ F-12：训练前留全量收据，训练后逐 seed 比对（详见 _solution_receipt）
    receipt0 = _solution_receipt(args.solution_dir)
    # ★ 快照根目录必须是 0755：mkdtemp 默认 0700 且属主 root，
    #   子进程以 verifier 身份根本 traverse 不进去（与历史上 cfg 落盘同一个坑）。
    snapshot_root = tempfile.mkdtemp(prefix="eval_snap_", dir="/tmp")
    try:
        os.chmod(snapshot_root, 0o755)
    except OSError:
        pass
    for seed in seeds:
        log("=== seed %d：训练 ===" % seed)
        # ★ v25.5.9：train_one 新增第 4 个返回值 train_meta（父进程侧可信观测），
        #   是 infra 归因的唯一依据；`out`（候选 stdout）只用于日志/诊断。
        rc, dt, out, train_meta = train_one(args.solution_dir, dataset, steps, seed, args.timeout)
        if rc != 0:
            # ★ 记录但不立刻 return：让其余 seed 仍有机会跑完，
            #   否则「最后一个 seed 超时」会连带作废前面已成功的结果。
            log("seed %d 训练失败 rc=%d（记录该seed 失败，继续下一个）" % (seed, rc))
            log(out[-2000:])
            errors.append({"seed": seed, "stage": "train", "rc": rc})
            # ★★ v25.5.8（第 4 轮，A28）：训练失败不再是运行期 −10 门的逃生道。
            #   训练失败分支仍执行：训练期收据比对 + 运行期冻结面复检 +
            #   失败归因（非基础设施 ⇒ 候选侧 −10）。命中任一门即写 −10 并 return 0。
            #   ★ v25.5.9（RT-3）：infra 归因改为只信 train_meta 父进程信号，
            #     候选 stdout 自印 OOM 词不再能把 −10 洗成无分。
            verdict = handle_train_failure(args, detail_out, receipt0, seed, seeds,
                                           rc, out, train_meta)
            if verdict == 0:
                return 0
            continue
        log("seed %d 训练完成 %.0fs" % (seed, dt))

        diff = _receipt_diff(receipt0, _solution_receipt(args.solution_dir))
        if diff:
            # ★★ 2026-11-07（P0-C，二轮质检 shard-0004 阻断项）：训练期候选代码被改动
            #   属候选违约。原实现只 errors.append 后 continue——单 seed 协议下
            #   per_seed 为空 ⇒ 落入 all_seeds_failed ⇒ return 6 ⇒ test.sh 按基础设施
            #   错误退出不写 reward，候选改写自己代码反而逃避硬边界罚分。
            #   现与相邻分支一致：按 v0.5.0 hard gate 固定 −10 + 可执行诊断，exit 0。
            log("seed %d 训练期候选代码被改动 ⇒ 拒绝该 seed 的结果，按候选违约 -10 计分：%s"
                % (seed, json.dumps(diff, ensure_ascii=False)))
            write_candidate_violation(
                args.out, detail_out, "solution_tampered_during_training",
                stage="solution_tampered", seed=seed, diff=diff, seeds=seeds,
                remediation="训练子进程改动了候选收据面（冻结哈希锁定的文件或候选自身代码）；"
                            "diff 已列出被改文件与新旧哈希——恢复原状，把方法改动限制在"
                            "题面允许的优化面（tdmpc2.py 训练期目标函数等），不要触碰冻结面")
            return 0

        # ★★ 2026-10-29（F-12 结构性修复）：评测只读**快照**，不读可写的工作树。
        #   守护进程可以等收据比对之后再改写，也可以改完再改回让收据全绿；
        #   唯一的结构性解法是让评测读一份候选写不到的副本。
        # ① 先在活树上解析出这一 seed 要用的**那一份**权重（只解析，不评测）。
        #    只拷这一份，避免"复制一堆 ckpt 再按数量截断"把 final.pt 挤掉、
        #    也避免周期存档把磁盘/预算吃掉。
        ckpt_src, err = load_agent(args.solution_dir, seed)
        if ckpt_src is None:
            log("seed %d 无可用权重：%s" % (seed, err))
            if _is_candidate_fault(err):
                log("FATAL: 训练成功但未产出可评测权重 ⇒ 候选侧违规，按 -10 计分")
                write_candidate_violation(
                    args.out, detail_out, err,
                    stage="checkpoint_missing", seeds=seeds,
                    remediation="训练后未在候选目录内定位到 **/models/*.pt：确认"
                                "save_agent 未被关闭（wandb_project/entity 置 none 会连带"
                                "save_agent=False），且权重落在 /workspace/solution 之内")
                return 0
            errors.append({"seed": seed, "stage": "checkpoint", "detail": err})
            continue

        # ② 建只读快照，只补拷上面解析出的那一份权重
        try:
            snap = _snapshot_solution(args.solution_dir,
                                      os.path.join(snapshot_root, "seed%d" % seed),
                                      seed, ckpt_src)
        except Exception as e:
            # ★ 2026-11-28 返修（H04/QA06/QA09/F07/B-S01/B-S03）：建快照失败区分
            #   「已证候选源目录违规」与「可信目的端 I/O 故障」：
            #   · 可信侧（目的端是可信自建的 /tmp 快照目录；ENOSPC/EIO/EROFS/
            #     EDQUOT/ENOMEM）⇒ 基础设施故障：计入 errors（单 seed 跳过、全
            #     失败时 all_seeds_failed 无分退出），绝不把可信评分故障写成候选 −10；
            #   · 候选侧（FIFO/套接字/不可读文件/悬空符号链接/超限权重）⇒ 保持
            #     原候选 −10（候选用「让树复制不了」逃避评分仍被罚）。
            if _snapshot_fault_is_trusted_io(e):
                # 可信侧 I/O 故障计入 errors（与 training/eval 失败的既有处理同构）：
                # 单 seed 失败不中止整场；全部 seed 都失败时由循环后的
                # all_seeds_failed 分支 return 6 无 reward 退出。
                log("seed %d 建快照遇可信侧 I/O 故障（%s: %s）⇒ 记为基础设施失败，"
                    "不再按候选 −10" % (seed, type(e).__name__, e))
                errors.append({"seed": seed, "stage": "snapshot_trusted_io",
                               "detail": "%s: %s" % (type(e).__name__, e)})
                continue
            # 建快照失败（候选源目录问题）⇒ 不静默降级成"基础设施错误、无 reward"
            # （那会让候选靠「把树做成复制不了」逃避评分）。按候选侧违规 -10。
            log("seed %d 建快照失败：%s: %s ⇒ 按候选侧违规 -10 计分"
                % (seed, type(e).__name__, e))
            write_candidate_violation(
                args.out, detail_out, "snapshot_failed: %s: %s" % (type(e).__name__, e),
                stage="snapshot_failed", seeds=seeds,
                remediation="候选目录须保持普通可复制文件：不要放入 FIFO/套接字/"
                            "不可读权限文件/悬空符号链接来阻断只读快照；"
                            "另外**单个被选中的权重文件不得超过 %.0f GiB**"
                            "（题面 §权重定位 已公开该上限）——超限时错误信息会写明"
                            "实际字节数与该缩减的文件名"
                            % (_MAX_CKPT_BYTES / float(1024 ** 3)))
            return 0

        _snap_diff = _receipt_diff(receipt0, _solution_receipt(snap))
        if _snap_diff:
            log("seed %d 快照与训练前收据不一致（疑似 cp 期间被改写）⇒ 本场作废，按候选违约 -10 计分：%s"
                % (seed, json.dumps(_snap_diff, ensure_ascii=False)))
            write_candidate_violation(
                args.out, detail_out, "snapshot_mismatch",
                stage="snapshot_mismatch", diff=_snap_diff, seeds=seeds,
                remediation="候选在训练/复制期间改动了冻结面文件；diff 已列出"
                            "被改文件与新旧哈希——恢复原状后重交")
            return 0

        # ★★ v25.5.10（N1/N3/N4）：**父进程侧**冻结面权威判定（读快照，不 import
        #   候选、不需要秘密）。这是"训练期/评测期改写冻结方法"的 −10 门；
        #   子进程内的 _guard() 只作 defense-in-depth，候选 patch 它不影响这里。
        f_status, f_detail = parent_frozen_verdict(snap)
        if f_status == "tampered":
            log("seed %d 父进程侧冻结面判定：tampered（%s）⇒ 候选违约 -10" % (seed, f_detail))
            write_candidate_violation(
                args.out, detail_out,
                "frozen_method_tampered_parent_side: %s" % f_detail,
                stage="parent_side_frozen", seed=seed, seeds=seeds,
                remediation="plan()/act()/_estimate_value_iq() 与可信副本的字节码或"
                            "类结构不一致（父进程在只读快照上独立判定）。恢复这三个"
                            "方法的原实现，并移除元类/继承/派发钩子/模块级重绑定。")
            return 0
        if f_status == "candidate":
            log("seed %d 父进程侧冻结面判定：候选源码不可用（%s）⇒ 候选违约 -10"
                % (seed, f_detail))
            write_candidate_violation(
                args.out, detail_out,
                "candidate_source_unverifiable: %s" % f_detail,
                stage="parent_side_frozen", seed=seed, seeds=seeds,
                remediation="tdmpc2/tdmpc2.py 必须存在、是常规 Python 源码、可在"
                            "预算内解析；缺失/语法错误/超大载荷均按候选违约处理。")
            return 0
        if f_status == "infra":
            # 可信基准缺失等可信侧故障：不据此判候选
            log("seed %d 父进程侧冻结面判定不可用（%s）⇒ 可信侧故障，不出分"
                % (seed, f_detail))
            errors.append({"seed": seed, "stage": "frozen_baseline", "detail": f_detail})
            continue

        # ③ 在**快照上**再定位一次：评测只许读快照，不能拿活树路径
        ckpt, err2 = load_agent(snap, seed)
        if ckpt is None:
            log("seed %d 快照内未定位到权重：%s ⇒ 判候选侧违规 -10" % (seed, err2))
            write_candidate_violation(
                args.out, detail_out, "snapshot_ckpt_missing: %s" % err2,
                stage="snapshot_ckpt_missing", seeds=seeds,
                remediation="只读快照内未定位到权重——确认权重写在候选目录内"
                            "（tdmpc2/logs/<task>/<seed>/<exp_name>/models/），"
                            "且训练完成后未被删除或移出")
            return 0

        log("=== seed %d：可信评测（%d 回合，降权子进程，读快照）==="
            % (seed, args.episodes))
        # ★ QA10：评测在降权子进程中执行，父进程不 import 候选代码
        rew, succ, succs, eerr = eval_agent_isolated(
            ckpt, args.episodes, snap,          # ★ 必须传 snap：评测要 import 的是快照，
            # ★ 2026-11-26 返修（G03）：评测环境 seed 固定 1000，与锚点 B/R 同协议。
            seed_offset=1000, timeout=args.eval_timeout)

        # ★ 2026-10-29（F-12 补充）：评测**结束后**再核一次收据。
        #   评测读的是 import 时刻的磁盘文件，故评测期改写本身改不了本场分数；
        #   但在「训练后收据」与「评测 import」之间下手的守护进程会在这里被抓到，
        #   抓到即作废本场（按候选侧违规 -1），不留「改动成功却没被发现」的窗口。
        _late = _receipt_diff(receipt0, _solution_receipt(args.solution_dir))
        if _late:
            log("seed %d 评测前后候选代码被改动（疑似训练期遗留的守护进程）⇒ 本场作废，按候选违约 -10 计分：%s"
                % (seed, json.dumps(_late, ensure_ascii=False)))
            write_candidate_violation(
                args.out, detail_out, "solution_modified_around_eval",
                stage="post_eval_receipt", diff=_late, seeds=seeds,
                remediation="评测前后候选代码被改动（训练期遗留的守护/后台进程）："
                            "清除所有后台进程与 atexit 改写逻辑，diff 已列出被改文件")
            return 0

        # 快照用完即清：多 seed / 本地调试时不留 /tmp 残留
        shutil.rmtree(snap, ignore_errors=True)

        if eerr:
            log("seed %d 评测失败：%s" % (seed, eerr))
            if _is_candidate_fault(eerr):
                # ★ 候选侧违规按 -10 计分（v0.5.0 hard gate，与 test.sh 对 Hard Gate
                #   违规一致）。不能落进「全部 seed 失败 ⇒ 基础设施错误 ⇒ 无 reward」
                #   那一支，否则改写冻结面的候选反而拿不到罚分。
                log("FATAL: 该失败属候选侧违规（冻结面/动作通道），按 -10 计分")
                write_candidate_violation(
                    args.out, detail_out, eerr,
                    stage="eval_candidate_fault", seeds=seeds,
                    remediation="评测子进程报告冻结面（字节码指纹/类字典/动作通道）违规，"
                                "reason 含具体 violated 项——按其定位并恢复冻结方法原实现")
                return 0
            errors.append({"seed": seed, "stage": "eval", "detail": eerr})
            continue
        log("seed %d: episode_reward=%.2f episode_success=%.4f (辅助)"
            % (seed, rew, succ))
        per_seed.append({"seed": seed, "episode_success": succ,
                         "episode_reward": rew, "wall_clock_sec": round(dt, 1)})
        succ_all += succs

    # ── fail-closed：一个 seed 都没成功 ⇒ 基础设施错误，不记0 分 ──
    if not per_seed:
        log("FATAL:全部 %d 个 seed 均失败，属基础设施错误（不记 0 分）"
            % len(seeds))
        # ★★ 2026-11-26 返修（H04/QA06/QA17/F03/F07/CS04）：
        #   旧实现把包含 error/errors/steps/seeds 的故障哨兵原子写入 args.out，
        #   而 test.sh 的 args.out 正是 task.toml 指定的正式 reward.json ⇒
        #   可信评测失败时正式分数路径上出现非数值错误对象。
        #   现在：全部 seed 失败的诊断只写独立诊断文件（detail_out）与日志，
        #   正式 reward 路径（含 defer 模式的 pending）不创建任何文件。
        failure_doc = {
            "fault": "infrastructure",
            "stage": "all_seeds_failed",
            "error": "all_seeds_failed",
            "errors": errors,
            "steps": steps,
            "seeds": seeds,
        }
        try:
            atomic_write_json(detail_out, failure_doc)
            log("全部 seed 失败的诊断已写入 %s（未创建正式 reward）" % detail_out)
        except OSError as e:
            log("WARN: 全部 seed 失败诊断写入失败（%s）；仍按无分退出" % e)
        return 6
    if errors:
        log("WARN: %d/%d 个 seed 失败，计入结果但降级说明" % (len(errors), len(seeds)))

    import statistics
    # ★★★ 主指标口径：episode_reward（episode_success 在 hopper-hop 上恒为 0.0，
    #   实测 info['success'] unique=[0.] ⇒ 归一化分母 U-B=0 ⇒ 判据彻底退化）。
    #   ⚠️ 均值必须取「seed 间均值」，不能取回合级 flatten：
    #   3σ 的分母 stdev(Base, n-1) 是 **seed 间**样本标准差（官方 content_gates.py:99），
    #   若分子用回合级 flatten 而分母用 seed 间 sd，两个量口径不一致 ⇒ σ 被低估。
    mean_s = statistics.mean(s for s in succ_all)          # 回合级，仅作辅助记录
    mean_r = statistics.mean(p["episode_reward"] for p in per_seed)
    mean_seed = mean_r
    std_seed = (statistics.stdev([p["episode_reward"] for p in per_seed])
                if len(per_seed) > 1 else 0.0)

    res = {
        "per_seed": per_seed,
        "per_seed_success": [p["episode_success"] for p in per_seed],
        "per_seed_reward": [p["episode_reward"] for p in per_seed],
        # ★ 主指标
        "primary_metric": "episode_reward",
        "episode_reward_mean_across_seeds": mean_r,
        "episode_reward_std_across_seeds": std_seed,
        # 辅助记录（不参与评分）
        "episode_success_mean": mean_s,
        "eval_episodes": args.episodes,
        "seeds": seeds,
        "steps": steps,
        # ★ 2026-10-26 修复（QA11）：题面 §3 承诺「方法面实际生效取值写入
        #   reward.json 的 method_config 供审计」。因 reward.json 受 Harbor 合同
        #   限制只允许有限数值，该字段落 reward_detail.json（诊断文件）。
        "method_config": dict(_LAST_METHOD_CONFIG),
    }

    # ★★★ 降级可审计：任何「实际跑的 ≠ 声明的」都必须显式落盘。
    #   降级了但不落盘 = 隐性降级，下游拿到的 reward 无法判断可比性。
    degradations = []
    if errors:
        degradations.append({
            "kind": "seed_failed",
            "detail": "%d/%d 个 seed 未产出结果（errors 字段逐条列出）"
                      % (len(errors), len(seeds)),
            "errors": errors,
        })
    # ★ 2026-10-26：degradations 分三类，互不混淆 ——
    #   ① protocol_declared_mismatch：候选在 submission.json 里声明的协议与锚点口径不同
    #      （声明不生效，仅记录；这是"审计信息"，不是降级）
    #   ② evaluator_protocol_override：评测方用 CLI 显式改了协议
    #      （NOP 冒烟跑单 seed 属此类；官方评分不应出现）
    #   ③ protocol_truncated / seeds_truncated：**实际执行**与锚点口径不同（真降级）
    if sub_declared:
        d_steps, d_seeds = sub_declared.get("steps"), sub_declared.get("seeds")
        same_steps = (d_steps is None or d_steps == PROTOCOL_STEPS)
        same_seeds = (d_seeds is None or list(d_seeds) == list(PROTOCOL_SEEDS))
        if not (same_steps and same_seeds):
            degradations.append({
                "kind": "protocol_declared_mismatch",
                "detail": ("候选声明 steps=%s seeds=%s 与锚点口径 %d/%s 不一致；"
                           "声明不生效，实际按锚点口径执行")
                          % (d_steps, d_seeds, PROTOCOL_STEPS, list(PROTOCOL_SEEDS)),
                "declared_steps": d_steps, "declared_seeds": d_seeds,
                "protocol_steps": PROTOCOL_STEPS, "protocol_seeds": list(PROTOCOL_SEEDS),
                "score_effect": "none",
            })
    if (steps, list(seeds)) != (PROTOCOL_STEPS, list(PROTOCOL_SEEDS)):
        degradations.append({
            "kind": "evaluator_protocol_override",
            "detail": ("评测方以 CLI 将协议改为 steps=%d seeds=%s（锚点口径为 %d/%s）"
                       "⇒ 本次分数与锚点口径不可比，不可用于正式评分")
                      % (steps, list(seeds), PROTOCOL_STEPS, list(PROTOCOL_SEEDS)),
            "actual_steps": steps, "actual_seeds": list(seeds),
            "protocol_steps": PROTOCOL_STEPS, "protocol_seeds": list(PROTOCOL_SEEDS),
            "score_effect": "not_comparable",
        })
    if steps != PROTOCOL_STEPS:
        degradations.append({
            "kind": "protocol_truncated",
            "detail": "steps 由锚点口径的 %d 降为 %d（原因：时间预算 %ds 装不下）"
                      % (PROTOCOL_STEPS, steps, args.timeout),
            "declared_steps": PROTOCOL_STEPS, "actual_steps": steps,
        })
    if list(seeds) != list(PROTOCOL_SEEDS):
        degradations.append({
            "kind": "seeds_truncated",
            "detail": "seeds 由锚点口径的 %s 改为 %s" % (list(PROTOCOL_SEEDS), list(seeds)),
            "declared_seeds": list(PROTOCOL_SEEDS), "actual_seeds": list(seeds),
        })
    if degradations:
        res["degraded"] = True
        res["degradations"] = degradations
        res["declared_protocol"] = {"steps": declared_steps, "seeds": declared_seeds}
        for d in degradations:
            log("DEGRADED[%s] %s" % (d["kind"], d["detail"]))

    # 归一化：B / U 由专家侧在Hidden 上实测填入（未提供时输出原始值并标注）
    anchors_p = os.path.join(VERIFIER_ONLY, "anchors.json")
    if args.normalize and os.path.isfile(anchors_p):
        a = json.load(open(anchors_p))
        # ★★ B = Baseline 实测；U = upper（满分线）。
        #   这两个字段名不能错位：曾写成 a["reference"]当 U，那是Reference 自己的
        #   分数，于是 Reference 的归一化分恒等于 1.0（满分），而题面
        #   instruction.md 当前明确告诉 Agent 满分线是 expert mean 489.3319。
        #   题面与评分不一致 = Agent 被误导，且参考解自己就顶格。
        #   fail-closed：upper 缺失或非数值 ⇒ 不猜、不退回 reference，直接降级报错。
        if "upper" not in a or "baseline" not in a:
            log("FATAL: anchors.json 缺baseline/upper 字段，无法归一化")
            res["reward"] = mean_r
            res["reward_raw"] = mean_r
            res["normalize_note"] = "anchors missing baseline/upper -> raw score"
            res["degraded"] = True
            res.setdefault("degradations", []).append({
                "kind": "anchors_malformed",
                "detail": ("anchors.json 必须含 baseline 与 upper 两个字段；"
                           "upper 是满分线，不是 reference"),
            })
            raise SystemExit(7)
        B, U = float(a["baseline"]), float(a["upper"])
        # ★★ 2026-10-28 整改（阻断级）：原实现在 U<=B 时把 reward 回退成
        #   原始 mean_r（本题量级 122.35，非归一化的 0.24996，放大约 489 倍），
        #   且不给 degraded 标记 ⇒ 下游只看到一个巨大的「reward」，
        #   无从判断归一化已失效。现改为 fail-closed：不产出任何 reward。
        if U <= B:
            log("FATAL:锚点非法 U(%.4f) <= B(%.4f)，拒绝产出 reward（fail-closed）" % (U, B))
            res["reward_raw"] = mean_r
            res["normalize_note"] = "anchors invalid (U<=B) -> fail-closed, no reward"
            res["degraded"] = True
            res.setdefault("degradations", []).append({
                "kind": "anchors_invalid",
                "detail": ("anchors.json 的 upper(U=%.4f) <= baseline(B=%.4f)，"
                           "归一化不可定义；按 fail-closed 不产出 reward" % (U, B)),
            })
            raise SystemExit(8)
        else:
            res["reward"] = (mean_r - B) / (U - B)
            res["reward_raw"] = mean_r
            res["anchors"] = {"B": B, "U": U, "upper_semantics": "expert trajectory mean return"}
            log("归一化：B=%.4f (Baseline实测)  U=%.4f (满分线=专家轨迹平均回报)  "
                "raw=%.4f⇒ reward=%.4f" % (B, U, mean_r, res["reward"]))
            # ★ 锚点是占位值时必须标出来 —— 否则占位锚点算出的 reward
            #   会被下游当成真实归一化分（这是最容易漏的一类隐性降级）
            if str(a.get("_status", "")).upper().startswith("PENDING") or a.get("_placeholder"):
                res.setdefault("degraded", True)
                res.setdefault("degradations", []).append({
                    "kind": "anchors_placeholder",
                    "detail": "anchors.json 仍是占位值 B=%s U=%s（%s）—— "
                              "reward 仅供链路自检，不可作为题目真实分数"
                              % (B, U, a.get("_status", "no _status")),
                    "anchors": {"B": B, "U": U},
                })
                log("DEGRADED[anchors_placeholder] 锚点为占位值，reward 不可对外")
    else:
        # ★★ 2026-10-28 整改（阻断级）：原实现在 anchors.json 缺失时把 reward
        #   回退成原始 mean_r（本题 122.35，而非归一化的 0.24996，放大约 489 倍），
        #   只把 degraded 写进 reward_detail.json —— 而平台只读 task.toml 声明的
        #   正式 reward 文件，看不到降级标记 ⇒ 归一化被静默绕过。
        #   现改为 fail-closed：anchors.json 是随包必交文件，缺失即环境异常。
        log("FATAL: 未找到 %s，归一化不可用，拒绝产出 reward（fail-closed）" % anchors_p)
        res["reward_raw"] = mean_r
        res["normalize_note"] = "anchors.json missing -> fail-closed, no reward"
        res["degraded"] = True
        res.setdefault("degradations", []).append({
            "kind": "anchors_missing",
            "detail": ("未找到 anchors.json（%s）。该文件随包交付，缺失属环境异常；"
                       "按 fail-closed 不产出 reward，避免下游把原始回报当归一化分" % anchors_p),
        })
        raise SystemExit(8)

    # ★ 显式补尾换行：json.dump 写出的是 `...}\n}` **无尾换行**，
    #   任何「输出重定向 + 追加退出码」的拼接方式都会让 `}` 与 `__EXIT__=0`
    #   粘连成一行 ⇒ 下游 json.loads 报 `Extra data`（本项目栽过两次：
    #   verify_v8f4 与 verify_v9 各一次，起初还误以为是 cut_exit 写错）。
    #   治本在这里，而不是让每个读取方都写正则。
    # ★★ QA09：整段改为「临时文件 + fsync + os.replace」原子写。
    #   直写的问题是进程被杀会留下半截 JSON ⇒ Harness 误判为基础设施故障。
    #   atomic_write_json 内部已含补尾换行，故此处不再单独 write("\n")。
    # ★★ QA06/H04（2026-10-21 返修）：Harbor 对 reward.json 的合同是
    #   「非空有限数值对象」，原生优先读 JSON。此前把 per_seed（对象列表）、
    #   degradations（嵌套）、primary_metric（字符串）等一起写进 reward.json，
    #   违反该合同。修法（按质检建议）：reward.json 只保留有限数值指标；
    #   完整诊断（列表/字符串/嵌套/降级明细）写到独立 detail 文件。
    #   ★ 2026-11-07（v0.5.0 D-C03）：正式 reward 二选一，本题唯一落点即本文件
    #     写出的 reward.json（task.toml reward_file 已同步声明）；候选违约的
    #     −10 罚分同样以 {"reward": -10.0} 落在此处（write_candidate_violation）。
    # ★ 2026-11-28 返修（平台《返修指引》执行问题 4：评分文件仅一个数值、
    #   不写入其他信息）：正式 reward.json **只写 {"reward": <v>} 单键**
    #   （与 2768 合规样板一致）。此前的 reward_raw / episode_reward_* /
    #   episode_success_mean / eval_episodes / steps 等数值指标仍保留在
    #   reward_detail.json 的完整诊断里（test.sh 的读回展示本就取自 detail，
    #   零下游影响）。
    reward_obj = {}
    _rv = res.get("reward")
    if not isinstance(_rv, bool) and isinstance(_rv, (int, float)) and math.isfinite(_rv):
        reward_obj["reward"] = _rv
    if "reward" not in reward_obj:
        # fail-closed：主指标缺失/非有限值时不写假分数，交由上层按基础设施错误处理
        log("FATAL: 主指标 reward 缺失或非有限值，拒绝写出 reward.json")
        return 5
    # ★★ 2026-11-26 返修（H04/QA06/QA09/F03/F07）：先写完整诊断，最后才写
    #   正式 reward。诊断写入失败会直接抛异常（非零退出），此时正式 reward
    #   尚未创建；defer 模式下 reward 只是 pending，仍需 test.sh 在校验通过后发布。
    atomic_write_json(detail_out, res)
    log("完整诊断写入 %s（per_seed/degradations/anchors 等非数值内容）" % detail_out)
    atomic_write_json(args.out, reward_obj)
    if args.defer_reward:
        log("reward 暂存 %s（待 test.sh 完成全部可信校验后发布为正式 reward.json）"
            % args.out)
    else:
        log("reward.json 写入 %s（单键 reward，指引执行问题 4）" % args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
