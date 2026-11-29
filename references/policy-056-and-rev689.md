# 平台最新政策速查手册（静态 `0.5.6-current.1` + 动态《返修指引 rev 689》）

## 一、现行静态质检 `0.5.6-current.1` 核心铁律

1. **统一单一标准，无默认历史豁免**：
   - 全部 90 个检查项（`G01~G03`、`QA01~QA21`、`H01~H05`、`T01~T02`、`F01~F07`、`CS03~CS05`、`A01~A06`、`B-C01~B-S03`）只输出二元结论（`通过 / 不通过`）。
   - 四项通用协议对所有题强制生效：
     1. **Oracle 标准入口**：`workspace/harbor_task/solution/solve.sh` 必须存在且调用同目录下真实求解实现；
     2. **传递依赖锁定**：Work 与 Judge 镜像均需锁定完整传递依赖闭包，离线资产必须可校验；
     3. **单一正式奖励文件**：每次正式评测只允许使用 `reward.json` 或 `reward.txt` 二选一（结合终检规范，统一推荐单键值 `{"reward": value}` 的 `/logs/verifier/reward.json`）；
     4. **四分支故障分流**：合法候选给真实有限分；候选门禁违规硬判 `-10`；评测/基础设施可信故障**不写正式分**并以非零码退出；超时中断独立留痕。
2. **`0.5.0 -> 0.5.6` 四大增量严审点**：
   - **历史归档双 reward 唯一性**：不仅查 `workspace/`，还深入 `expert_evidence/` 与 `optimization_evidence/`，只要同目录共存 `reward.json` 与 `reward.txt`，两者差值超过 `1e-12` 直接判 `H04 / reward_protocol` 不通过。
   - **豁免前置条件反噬**：严禁随手填写 `historical_calibration_source_gap`；一旦现行评分协议/锚点发生变更，该豁免前置条件失效并直接反判 `CS03 / A03` 不通过。
   - **采用方法溯源**：当 `adopted_method_id != "paper_faithful"` 时，必须存在 `adopted_method/provenance.json` 闭环绑定。
   - **候选可见集 `V_public` 双向对齐**：`tests/` 中的所有硬拦截条件必须在 `instruction.md` 或 `environment/Dockerfile` 实际拷入的公开文件集 `V_public` 中明确告知候选。

---

## 二、《AutoResearch 任务构建与 Rollout 返修指引（rev 689）》16 条红线

### 构建阶段 9 条
1. 包体与构建后镜像 `<= 50 GiB`（强烈推荐 `<= 20 GiB`），镜像单层及单文件 `<= 5 GiB`。
2. 架构固定 `linux/amd64`，**构建阶段严禁调用或探测 GPU**（预编译算子须显式设 `TORCH_CUDA_ARCH_LIST`）。
3. 遇外网 404/429/522 波动的资源（HuggingFace、GitHub Release、特殊源码包）必须随包离线化（`file:` 或本地 wheel/deb 且带完整索引验签）。
4. **严禁使用 `snapshot.ubuntu.com`**。
5. **严禁使用 BuildKit `--mount=type=secret`**。
6. **整个提交包（含证据目录）只允许存在唯一一个 `workspace/harbor_task/task.toml`**。
7. **`task.toml` 严禁填写 `docker_image`**。
8. **严禁使用 Docker Compose**。
9. CPU 任务（`gpus = 0`）不在 `task.toml` 锁死核数与内存数值。

### 运行与终检阶段 7 条
10. **内场宿主为 `Linux 5.4` 内核**：Landlock（需 `>= 5.13`）必然返回 `ENOSYS(38)` 失败；隔离须使用不重挂 `procfs` 的 `unshare -Ur` 或 `bubblewrap`。
11. GPU 题须兼容 `H20`（Hopper `sm_90`）且基础镜像 **CUDA 版本 `<= 12.2`**。
12. 正式评分文件 `/logs/verifier/reward.json` 必须为**严格单键值 `{"reward": value}`**。
13. 运行时除 `/workspace`、`/tmp`、`/logs` 外应视为只读文件系统。
14. 终检 1 小时预跑严查 `AgentTimeoutError`，禁止脚本含无意义固定长 `sleep`。
15. 面向 Solver 的 `instruction.md` 必须迁出属于作者准入责任的 `3σ` 多 seed 校准要求。
16. Reference 归一化得分必须严格落在 **`[0.15, 0.80]`**。

---

## 三、常见「双标张力区」避坑指南（静态 `0.5.6` vs 内场构建）

1. **磁盘容量声明 vs `task.toml` 禁 `storage_mb`**：
   - `0.5.6` 静态质检在 `QA15` 中曾以「`task.toml` 与 `instruction.md` 均未声明 Work/Judge 磁盘容量需求」为由打回（如 `0340-v30`、`2001-v60`）；
   - 而旧预检 `check_package.py` 与内场部分调度器不支持 `task.toml` 启动阶段硬写 `storage_mb`。
   - **最优合规做法**：在 `instruction.md` 的资源预算段与补充材料资源说明中明确写出 Work/Judge 预计磁盘需求与安全上限（如 `>= 20 GiB` 可用空间），同时核对当前批次 `task.toml` 模板口径，避免在「未声明磁盘」与「非法 `storage_mb`」之间反复拉锯。
2. **CPU 题（`gpus = 0`）资源段**：
   - 当某阶段明确为纯 CPU 任务（`gpus = 0`）时，遵循《返修指引 rev 689》不锁死具体核数与内存限额；但若题目本身的科学约束就是受限内存/单核，须在 `instruction.md` 写明科学依据。
3. **非官方软件源与离线依赖闭包**：
   - 严禁在 `Dockerfile` 中添加未批准的第三方 PPA（如 `ppa:deadsnakes/ppa`）或使用浮动 `apt-get install <pkg>` 而不钉版本；
   - 离线化时须确保 `requirements*.txt` 与 `constraints*.txt` 之间不存在同包（大小写/短横线归一化后）异版冲突，且 `Dockerfile` 精确钉版的 `apt` 包在本地 `debs/Packages` 中逐一存在。

