# 平台最新政策语义对齐速查手册（静态 `0.5.6` + 官方平台专项 `B-C01~B-S03` + 《返修指引 rev 689》 + ICM）

> **分级总原则**：
> - **`P0`（硬阻断）**：平台解析/内核/安全/官方 L0 100% 必然拒收或必崩的确定性违规；
> - **`P1`（高危预警，不阻断 `exit 0`）**：平台「不保证内部兼容性」、需单独评审/提前申报、或静态与终检存在口径收紧差异的不确定风险项；
> - **`P2`（工程建议）**：最佳实践提醒。

---

## 一、现行静态质检 `0.5.0 / 0.5.6-current.1` 核心语义

1. **统一单一标准，无默认历史豁免**：
   - 全部 90 个检查项输出二元结论（`通过 / 不通过`）。`L0` 与延续项目必需（`method_space`、`reference_calibration`、`third_party_source`）有确凿证据才阻断，其余 `L1/L2/scope` 记录建议不默认拒收。
   - **静态边界**：无实际镜像 size、无内网运行日志、`provider=unknown`、或单纯「1 小时超时无分」**不单独判静态失败**，也不索要内网 tag/新实跑。
   - **历史记录边界**：当前选中坏 `reward` 原生解析失败是 `H04` 实错，**已废弃的历史坏记录不自动否定当前包**；但 `0.5.6` 会核查归档中双 `reward.json` + `reward.txt` 唯一性，故历史归档双文件统一报 `P1` 风险预警。
2. **所有题统一四项默认协议**：
   1. **Oracle 标准入口（`H01/H02`）**：必须提供 `workspace/harbor_task/solution/solve.sh` 且调用真实求解实现（实现文件名与语言不限，严禁引用 Verifier 独占的 `/tests/`）；
   2. **依赖锁定与官方源（`H03 / B-C03 / B-C04`）**：必要依赖构建期固定预装（严禁 `requirements` vs `constraints` 冲突、离线 `Packages` 缺钉版、第三方 PPA、`trusted=yes`/关签名绕过）；非 npm 优先生态官方源（不配清华等非官方源，除非有批准依据）；实际使用 npm 时必须配置 `https://bnpm.byted.org`（`B-C04`）；
   3. **唯一正式奖励文件（`H04 / F07 / B-S03`）**：同次正式运行只输出 `reward.json` 或 `reward.txt` 二选一；静态允许含主 `reward` 键及辅助字段，**但内场终检《返修指引》执行 #4 要求仅含单键值 `{"reward": value}`**（故多键标 `P1` 预警）；
   4. **四分支故障归因（`H04 / QA06`）**：合法候选给真实有限分；确凿候选违约写 `-10` 加可执行诊断；可信评测/基础设施故障**绝不写 `0.0` 或错误对象进正式分**，须无分且非零退出。

---

## 二、内场构建与终检（《返修指引 rev 689》+ ICM + `innerfield-deployment.md`）精确分级表

### A. 确定必死项（`P0` 硬阻断）
1. **唯一 `task.toml`（`B-C01` / Case 6）**：全包只允许存在唯一一份 `workspace/harbor_task/task.toml`。
2. **禁 `docker_image`（`B-C02`）**：专家源包 `task.toml` 严禁配置 `docker_image`（内网无法直连 Docker Hub）。
3. **禁 `snapshot.ubuntu.com`（构建 #4）**：明文禁止 Ubuntu 时间戳快照源。
4. **固定 `linux/amd64`（ICM）**：严禁显式声明 `linux/arm64` 等非 x86_64 目标平台。
5. **`Linux 5.4` 沙箱内核硬不兼容（执行 #1 / Case 5）**：
   - 无 `ENOSYS(38)`/`audit_only` 回退的真实 Landlock 系统调用（必返 `ENOSYS`）；
   - 无回退的裸 `unshare -m/-p/-n/-i/-u/-C/-T` 未配合 `-U/-Ur`（实测全部 `EPERM`）；
   - 无回退的 `unshare --mount-proc`（实测新 `procfs` 挂载被拒绝）；推荐改用 `unshare -Ur`（不重挂 procfs）或 `bubblewrap`。
6. **单容器内场边界（`innerfield-deployment.md`）**：严禁 Docker-in-Docker、宿主 `/var/run/docker.sock` 或任务内另建计算容器。
7. **资产完整性（Case 3 / `F07`）**：严禁交付 Git LFS 空壳指针文本冒充真实模型/数据二进制。
8. **安全与体量底线**：严禁明文硬编码真实 API Key/Token；整包体积 `> 50 GiB`；Reference 归一化分超出 `[0.15, 0.80]`（`G03`）。

### B. 兼容性不确定 / 需申报 / 单独评审项（`P1` 高危预警，不阻断 `exit 0`）
1. **CUDA 非 `12.2`（执行 #3）**：原文为「只能使用 12.2 版本，其他版本**无法保证内部兼容性**」——凡 `!= 12.2`（过高或过低）及非 `cu122` 轮子统一 `P1` 预警。
2. **Docker Compose（构建 #9 + ICM）**：默认单容器链路不支持，但 ICM 明确**依赖多服务须单独评审，严禁删服务强行适配改变题目语义**。
3. **BuildKit `--mount=type=secret`（构建 #6 + Case 1 + ICM）**：未提前向平台申报注入通道必报 `not found`，建议评估合理性或转离线依赖。
4. **构建上下文单文件 `> 5 GiB` / 总量 `20~50 GiB`（构建 #1）**：镜像单层 Layer 上限 5G，确实无法压缩须向平台说明原因。
5. **非 `/workspace` 沙箱只读风险（执行 #5）**：原文明文指出沙箱内非 `/workspace` 目录（含 `/dev`、`/root`、`/opt`、**`/tmp`**）均可能只读，运行时临时文件与输出应优先落 `/workspace` 内。
6. **`gpu_types` 缺失 `H20`（执行 #2）**：指引建议不写 `gpu_types`；若写但不含 `H20` 报 `P1`（含 `H20` 仅 `P2` 提醒）。
7. **其他 `P1` 预警**：`snapshot.debian.org` 偶发波动、构建期 `nvidia-smi`/`torch.cuda` 探测、CPU 阶段（`gpus=0`）显式写核数内存、1h 固定长 `sleep >= 60s`（执行 #7）、题面残留作者侧 `3σ` 校准说明、`chmod 777`、`curl|sh`、`trusted=yes`/关签名绕过（B-P02）、清华/阿里等非官方镜像源（B-C03）。

---

## 三、常见「双标张力区」避坑指南
- **磁盘容量声明 vs `task.toml` 禁 `storage_mb`**：`0.5.6` 静态 `QA15` 要求明确 Work/Judge 磁盘需求，而旧 `check_package` 拒收 `storage_mb`。最佳实践是在 `instruction.md` 与资源卡中明确磁盘容量说明，同时对齐当批 `task.toml` 口径。
- **多键 `reward.json`**：静态允许含辅助诊断键的 JSON，动态终检执行 #4 要求严格单键值 `{"reward": v}`；新题统一写成单键值 `reward.json` + 独立 `reward_detail.json` 最省心。
