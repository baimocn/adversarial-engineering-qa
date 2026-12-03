# 平台最新政策语义对齐速查手册（静态 `0.5.6-current.2` + 官方平台专项 `B-C01~B-S03` + 《返修指引 rev 819》 + ICM）

> **文件名说明**：本文件名为历史遗留（`rev689`），内容已全量对齐现行《返修指引 **rev 819**》与 `0.5.6-current.2`。为不破坏外部引用未改名；阅读时以正文版本号为准。

> **分级总原则**：
> - **`P0`（硬阻断）**：平台解析/内核/安全/官方 L0 100% 必然拒收或必崩的确定性违规；
> - **`P1`（高危预警，不阻断 `exit 0`）**：平台「不保证内部兼容性」、需单独评审/提前申报、或静态与终检存在口径收紧差异的不确定风险项；
> - **`P2`（工程建议）**：最佳实践提醒。

---

## 一、现行静态质检 `0.5.6-current.2` 核心语义

1. **统一单一标准，当前可信缺陷绝不以历史豁免放行**：
   - 全部 90 个检查项（当前静态评估 50 项）输出二元结论（`通过 / 不通过`）。`L0` 与延续项目必需（`method_space`、`reference_calibration`、`third_party_source`）有确凿证据才阻断，其余 `L1/L2/scope` 记录建议不默认拒收。
   - **静态边界**：无实际镜像 size、无内网运行日志、`provider=unknown`、或单纯「1 小时超时无分」**不单独判静态失败**，也不索要内网 tag/新实跑。
   - **历史记录与校准同协议边界（`current.calibration_boundary_eval_order`）**：已废弃的历史坏记录不自动否定当前包，但**当前代码只要改变了已校准锚点运行的训练期评测/环境/RNG 消耗顺序**（例如把 `step == max_steps` 边界 `eval()` 跨过最后一次采样/梯度更新，而 `eval()` 未保存恢复 RNG 或共用了 `env`），即被定性为当前可信协议缺陷（`G03/QA02/QA03/QA04/QA13/QA19` 阻断，连带拒绝 `historical_calibration_source_gap` 豁免）！正确做法是恢复循环内原边界 `eval()`/RNG 顺序，并在全部更新结束后另补最终 `eval()`。
   - **实际运行 GPU 声明对齐（`current.actual_gpu_declaration_conflict`）**：若正式 B/R `result.json`（`hardware.nvidia_smi_gpu_names`）或 `task.toml` 实测说明证实了专家实际运行卡型（如 `RTX 4080 SUPER`），`task.toml` 中申请 GPU 的角色必须声明 `gpu_types = ["H20", "<专家实际GPU>"]`，不得填写与实测材料相悖的 `L20` 等第二项（`H03/QA15/QA17/F06` L0 阻断）。
2. **所有题统一四项默认协议**：
   1. **Oracle 标准入口（`H01/H02`）**：必须提供 `workspace/harbor_task/solution/solve.sh` 且调用真实求解实现（实现文件名与语言不限，严禁引用 Verifier 独占的 `/tests/`）；
   2. **依赖锁定、离线闭包与官方源（`H03 / B-C03 / B-C04 / B-P07 / B-P15`）**：必要依赖构建期固定预装（严禁 `requirements` vs `constraints` 冲突、离线 `Packages` 或 `--find-links` 缺钉版包、第三方 PPA、`trusted=yes`/关签名绕过）；非 npm 优先生态官方源；实际使用 npm 时必须配置 `https://bnpm.byted.org`（`B-C04`）；
   3. **唯一正式奖励文件（`H04 / F07 / B-S03`）**：同次正式运行只输出 `reward.json` 或 `reward.txt` 二选一；静态允许含主 `reward` 键及辅助字段，**但内场终检《返修指引》执行 #4 要求仅含单键值 `{"reward": value}`**（故多键标 `P1` 预警）；
   4. **四分支故障归因（`H04 / QA06`）**：合法候选给真实有限分；确凿候选违约写 `-10` 加可执行诊断；可信评测/基础设施故障**绝不写 `0.0` 或错误对象进正式分**，须无分且非零退出。

---

## 二、内场构建与终检（《返修指引 rev 819》+ 原生 Harbor `TaskConfig` + ICM）精确分级表

### A. 确定必死项（`P0` 硬阻断）
1. **唯一 `task.toml` 与原生 Harbor `[task].name`（`B-C01` / Case 7）**：全包只允许唯一一份 `workspace/harbor_task/task.toml`；若包含 `[task]` 表，**必须**提供 `<org>/<name>` 格式的 `name` 字段（缺失 `name` 会在 `prepare` 阶段直接报 `task.name Field required` 阻断构建）。
2. **禁 `docker_image`（`B-C02` / 构建 #8）**：专家源包 `task.toml` 严禁配置 `docker_image`（内网访问 `registry-1.docker.io` 返回 `Network is unreachable`）。
3. **禁 `snapshot.ubuntu.com`（构建 #4）**：明文禁止 Ubuntu 时间戳快照源。
4. **固定 `linux/amd64`（ICM）**：严禁显式声明 `linux/arm64` 等非 x86_64 目标平台。
5. **内场沙箱内核实测红线（《返修指引 rev 819》执行 #1 探针表：CPU `5.10.135+` / H20 `5.15.152.bsk.10-amd64`）**：
   - 无 `ENOSYS(38)`/`audit_only` 回退的真实 Landlock 系统调用（CPU 与 H20 均返回 `ENOSYS`）；
   - 不先建 `user namespace` 直接建 `mount/pid/net/ipc/uts/cgroup/time` 命名空间（CPU 与 H20 均返回 `EPERM`）；
   - **新挂载 `/proc`（含 `unshare --mount-proc`、`bwrap --proc /proc`、`mount -t proc`）**：**H20 沙箱实测在挂载 `/proc` 时被拒绝**！必须使用**不挂载新 `/proc`** 的 `bubblewrap` 或两步法 `unshare(CLONE_NEWUSER)` -> 写 `setgroups/uid_map/gid_map` -> `unshare(CLONE_NEWNS)` + 私有 `tmpfs` + `bind mount` + 只读 `remount`（写入被 `EROFS` 拒绝）；
   - **`seccomp`**：CPU 与 H20 沙箱实测均支持安装并实际拦截系统调用。
6. **共享内核容器 `RLIMIT_NPROC` + 通用 UID + BLAS 线程 `EAGAIN`（终检高频崩盘项）**：
   - 容器无独立 userns 时，Linux 内核按整台宿主机汇总同一 UID 的进程与线程数。在父进程/`preexec_fn` 设置极低 `RLIMIT_NPROC`（如 `1`~`64`）或切换到 `1000/10001/65534(nobody)` 等通用 UID、或未在导入 `numpy/torch` 前固定 `OMP_NUM_THREADS=1`、`OPENBLAS_NUM_THREADS=1`、`MKL_NUM_THREADS=1`，必触发 `BlockingIOError: [Errno 11]` 无分失败。
7. **单容器内场边界（`innerfield-deployment.md`）**：严禁 Docker-in-Docker、宿主 `/var/run/docker.sock` 或任务内另建计算容器。
8. **资产完整性（Case 3 / `F07`）**：严禁交付 Git LFS 空壳指针文本冒充真实模型/数据二进制。
9. **安全与体量底线**：严禁明文硬编码真实 API Key/Token；整包体积 `> 50 GiB`；Reference 归一化分超出 `[0.15, 0.80]`（`G03`）。

### B. 兼容性不确定 / 需申报 / 单独评审项（`P1` 高危预警，不阻断 `exit 0`）
1. **CUDA 非 `12.2`（执行 #3）**：原文为「只能使用 12.2 版本，其他版本**无法保证内部兼容性**」——凡 `!= 12.2`（过高或过低）及非 `cu122` 轮子统一 `P1` 预警。
2. **Docker Compose（构建 #9 + ICM）**：默认单容器链路不支持，但 ICM 明确**依赖多服务须单独评审，严禁删服务强行适配改变题目语义**。
3. **BuildKit `--mount=type=secret`（构建 #6 + Case 1 + ICM）**：未提前向平台申报注入通道必报 `not found`，建议评估合理性或转离线依赖。
4. **构建上下文单文件 `> 5 GiB` / 总量 `20~50 GiB`（构建 #1）**：镜像单层 Layer 上限 5G，确实无法压缩须向平台说明原因。
5. **非 `/workspace` 沙箱只读风险（执行 #5）**：原文明文指出沙箱内非 `/workspace` 目录（含 `/dev`、`/root`、`/opt`、**`/tmp`**）均可能只读，运行时临时文件与输出应优先落 `/workspace` 内（或带可写回退）。
6. **`gpu_types` 缺失 `H20`（执行 #2）**：《返修指引 rev 819》建议不写 `gpu_types`，若必须写（或静态 `0.5.6-current.2` 有实际卡核验）则写 `gpu_types = ["H20", "<实际使用卡型>"]`；不含 `H20` 报 `P1`。
7. **其他 `P1` 预警**：`[task].name` 缺少 `<org>/` 斜杠命名空间、单次合并 `unshare(CLONE_NEWUSER|CLONE_NEWNS)` 未分两步写 `uid_map`、中高等 `RLIMIT_NPROC` 配通用共享 UID、`snapshot.debian.org` 偶发波动、构建期 `nvidia-smi`/`torch.cuda` 探测、CPU 阶段（`gpus=0`）显式写核数内存、1h 固定长 `sleep >= 60s`（执行 #7）、题面残留作者侧 `3σ` 校准说明、`chmod 777`、`curl|sh`、`trusted=yes`/关签名绕过（B-P02）、清华/阿里等非官方镜像源（B-C03）。

---

## 三、常见「双标张力区」避坑指南
- **`gpu_types` 填法统一方案**：当正式 B/R `result.json` 记录了实际 GPU（如 `RTX 4080 SUPER`）时，统一填 `gpu_types = ["H20", "<专家实际GPU>"]`，**同时满足** `0.5.6-current.2` 静态契约与《返修指引 rev 819》执行 #2！
- **磁盘容量声明 vs 旧版 `check_package`**：`0.5.6` 静态 `QA15` 要求明确 Work/Judge 磁盘需求，建议在 `instruction.md` 与 `task.toml` 同时写清磁盘容量预算。
- **多键 `reward.json`**：静态允许含辅助诊断键的 JSON，动态终检执行 #4 要求严格单键值 `{"reward": v}`；统一写成单键值 `reward.json` + 独立 `reward_detail.json`（先写 detail 后原子写 reward）。
