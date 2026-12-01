# 38+ 份真实质检报告高频死法与反模式字典（实战血泪库）

本字典直接提炼自本地与 E 盘归档的 `0340 / 0566 / 0823 / 1841 / 1852 / 2001 / 2604 / 2768` 共 38+ 份平台真实质检报告，供自检与返修对照排雷：

| 类别 | 真实打回典型症状 | 对应检查项 / Rule | 根因剖析与防复发铁律 |
| :--- | :--- | :--- | :--- |
| **1. 历史双分文件冲突** | `expert_evidence` 或 `optimization_evidence` 某轮快照里同时躺着 `reward.json` 和 `reward.txt`，一个写归一化前原始分，一个写归一化后分 | `H04` / `reward_protocol` | `0.5.6` 对全包所有含分目录核查 `1e-12` 唯一性；清理历史残留双文件或核实真实主分文件，且正式 `tests/` 严禁双写。 |
| **2. 豁免声明自爆** | 修了 `grader.py` 锚点或门禁后，仍保留旧版 `historical_calibration_source_gap` 豁免说明 | `CS03` / `reference_calibration` | 协议已变则历史校准豁免前置条件自动作废；协议变更后要么绑定同协议实跑校准证据，要么移除无效豁免话术。 |
| **3. 守卫名词作用域扩圈** | `instruction.md` 写禁止 `file's name` 含某词，`grader.py` 用 `for name in dirs + files` 连子目录名一起封杀 | `QA11` / `task_contract` | 典中典语义漂移（小模型必漏，平台严审必抓）。评测 AST 每一条 `if` 的主语必须与题面主语 1:1 严格同构。 |
| **4. 字符 vs 字节口径缝** | 题面写代码长度 `<= N characters`，评测脚本用 `Path.stat().st_size` 或 `len(s.encode('utf-8'))` | `QA11` / `task_contract` | 只要候选写一行中文/数学 Unicode 注释就会在边界处被误杀 `-10`；必须统一写明 `UTF-8 bytes` 或统一用字符 `len()`。 |
| **5. 宽泛异常误判 `-10`** | `try: score() except Exception: write_reward(-10)` | `H04` / `runtime_failure` | 把评测镜像缺包、磁盘满等平台/作者故障全扣到候选头上判 `-10`；必须仅对显式 `CandidateGateError` 判 `-10`，未知异常不写分直接非零退出。 |
| **6. 离线源缺签名链** | `Dockerfile` 配了 `deb file:/opt/...` 却没生成 `InRelease` 也未配本地源信任参数 | `QA15` / `dependency_lock` | Ubuntu 20.04/22.04 `apt-get update` 默认拒绝无签名源，内场断网构建当场失败。 |
| **7. 采用方法缺溯源** | `adopted_method_id` 设为优化轮改进版而非 `paper_faithful`，却漏放 `adopted_method/provenance.json` | `B-C01` / `artifact_binding` | 非原论文忠实复现作为基准方法时，必须提供 `provenance.json` 交代演化轨迹与代码绑定。 |
| **8. 内场沙箱隔离与 H20 `/proc` 崩盘** | 评测防作弊用了 `landlock`、`unshare --mount-proc` 或 `bwrap --proc /proc`，或单步 `unshare(CLONE_NEWNS)` | `H03` / `runtime_failure` | 内场 CPU (`5.10.135+`) 与 H20 (`5.15.152`) 均禁 Landlock (`ENOSYS`)，且 **H20 拒绝新挂 `/proc`**！一律用不挂新 `/proc` 的 `bubblewrap`，或两步法 `unshare(CLONE_NEWUSER)` -> 写 `uid_map/gid_map` -> `unshare(CLONE_NEWNS)`。 |
| **9. 备份残留多 `task.toml` 或缺 `[task].name`** | 留了备份 `task.toml`，或 `[task]` 表只写 `title` 漏写 `<org>/<name>` 格式的 `name` | `B-C01` / `harbor_format` | 多 `task.toml` 或 `[task]` 缺 `name` 会在原生 Harbor `TaskConfig` `prepare` 阶段直接报 `Field required` 拒交镜像构建。 |
| **10. 单点修补副本失步** | 改了 `tests/grader.py` 的阈值或超时，忘了同步改 `instruction.md` 和 `supplement/` 表格 | `QA11` / `G03` | 每次返修前必须先跑 `gate_replica_sync.py` 列出同一常数的全部引用点，成组原子修改。 |
| **11. 边界 `eval()` 推迟改变校准 RNG 轨迹** | 为修公开 Dev 读取最终模型，把循环内 `step == steps` 的 `eval()` 推迟到末次采样/梯度更新之后，但 `eval()` 复用 `env` 且消耗全局 RNG | `G03` / `reference_calibration` | `0.5.6-current.2` 对照 `train.log` 先后顺序判定协议变更并拒绝历史豁免！必须保留循环内原边界 `eval()`，待循环彻底退出不再更新后再补一次最终 `eval()`。 |
| **12. `gpu_types[1]` 与正式实测 GPU 冲突** | `optimization_evidence` 正式 `result.json` 实跑卡为 `RTX 4080 SUPER`，但 `task.toml` 填了模板 `["H20", "L20"]` | `H03 / QA15` / `task_contract` | `0.5.6-current.2` 与《返修指引 rev 727》要求首项 `H20`、第二项如实填写已交材料证实的专家实际运行卡型 `["H20", "<实际卡型>"]`。 |
| **13. 共享内核 `RLIMIT_NPROC` + 通用 UID 触发 `Errno 11`** | 父进程/`preexec_fn` 先设 `RLIMIT_NPROC=1` 再切 `10001`/`65534` 启动 Python 且未锁单线程 BLAS | `H04` / `runtime_failure` | 无独立 userns 时宿主机按整机统计同 UID 进程+线程数，必报 `BlockingIOError: [Errno 11]` 无分！须换专用高 UID（或 `CLONE_NEWUSER`）、子进程内后置设限并在导入 `numpy/torch` 前设 `OMP/OPENBLAS/MKL_NUM_THREADS=1`。 |
