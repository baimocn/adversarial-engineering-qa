# L2 四模块闭环深度语义对抗精审协议（v4.4 · 严格对齐官方 0.5.6-current.2 + 返修指引 rev 727）

> **核心原则（反过拟合 & 反幻觉 & 双轨分离）**：
> 1. **双轨分离不混判**：优先聚焦轨道一 **`static_056`**（官方 `0.5.6-current.2` L0 + 3 项项目必需：`G01/G03/B-C03·C04`）；轨道二 **`rollout_rev689`**（对齐《返修指引 rev 727》与原生 Harbor `TaskConfig`：`[task].name`、H20 禁新挂 `/proc`、两步 `unshare`、共享内核 `RLIMIT_NPROC + 通用 UID + BLAS 线程` `EAGAIN`、Landlock `ENOSYS`、`CUDA != 12.2`、纯 CPU 锁核、题面 `3σ`、`reward.json` 多键等内场构建/运行预警）单独归档，**绝不让 `rollout_rev689` 预警项占用主审查轮数或混淆 `static_056_decision`**。
> 2. **强制反证防幻觉铁律**：
>    - 凡准备上报「题面/Starter 未披露 X」的缺陷，**必须先对 `instruction.md` 与 `environment/starter/` 执行字面检索（`grep`）确认 0 命中**，严禁仅凭速读印象臆断未披露；
>    - 凡准备上报代码/库 API/依赖/权限缺陷，**必须核对实际代码行号、上下文及同目录 `requirements*.txt` / `Dockerfile` 原文**；
>    - 若经核查 L1 某条静态告警实际不成立（如存在并发排空线程），请记录为低级别辟谣说明，切勿盲目复读。
> 3. **模型等级建议**：推荐主力强模型执行全量精审；若在轻量/小模型下执行，强烈建议按下方 **M1–M4 四模块分治并审**，消除单上下文注意力稀释与随机漏检。

---

## 输入上下文准备

启动 L2 前须已运行 `gates/run_all_gates.py --keep-prepared`，优先读取：
1. `qa_gate_report.json`（重点先看 `static_056_findings` 与 `l0_official_meta.precheck_active_counts`，再单独浏览 `rollout_rev689_findings`）；
2. `contract_surface.json`（含 `v_public_copies`、`capacity_constants`、`verifier_rejection_branches` 与 **`l2_audit_targets`** 四模块文件索引）；
3. 严禁只读 `workspace/harbor_task/` 而漏读 `environment/public_eval/` 与 `expert_evidence/best_method/`！

---

## 四大通用必查模块（映射官方 `engineering-review` + `delivery-contract-review`，缺一不可）

### 模块 M1：`score_paths` 四结果路径与运行时完整闭环（`H04 / QA06 / QA09 / F07`）
围绕 `l2_audit_targets.m1_score_paths`（`tests/*.py`、`tests/*.sh`）逐分支验证：
1. **路径 1 · 正常候选执行完备性**：
   - 合法候选输出在全链路（加载、数值精度/dtype 转换、子进程权限降级目录穿越、导入与调用依赖库 API、评分指标计算）中是否存在必然崩溃或改变预测结果的缺陷？（如 `float64/int64` 强转降精度改变 `argmax`、不同 batch 混合 dtype 退化、模块顶层调用所钉版本不存在的 API、降权 `nobody` 无法穿越 `0700` 父目录）。
2. **路径 2 · 候选违规拒绝归因（`-10` + 可执行诊断）**：
   - 候选可控的无效交付（缺失/空/截断/非 dict/非法序列化权重、损坏配置 JSON、全零权重致除零、非法输出 shape）是否**全部**收敛至候选拒绝 **`-10`**（而非落入 `exit(3)` 无分、而非写 `-1` 轻罚、而非写 `0.0`）？
   - 拒绝分支输出的 `remediation` 诊断说明是否与现行题面/代码协议一致（不残留旧版错误格式指引）？
3. **路径 3 · 可信侧/基础设施故障隔离（无分 + 非零退出）**：
   - 候选导入前或可信侧专属阶段的故障（可信目录创建/拷贝 `ENOSPC/EIO`、可信测量脚本缺失、子进程 `hello`/租约握手失败、可信 `env.reset()/env.step()` 异常、私有资产缺失、沙盒建立失败）是否严格返回**无正式 reward + 非零退出**？
   - 严禁把可信故障误判为候选 `-10`，严禁向正式 `reward.json` 写 `0.0` 或非数值 `{"error": ...}` 哨兵对象！
4. **路径 4 · 中断、清理与落盘时序 + 防作弊与沙箱兼容边界**：
   - `tests/test.sh` 是否在调用任何评分脚本之前最先清理残留的正式 `reward.json`/`reward.txt`？正式 `reward` 是否严格在所有后置校验与诊断写完之后作为最后一步原子落盘（避免中途 `set -e` 失败留下脏分）？
   - 隔离边界是否存在软失败/缺回退泄漏或内场沙箱自爆风险（如子进程先导入候选再收紧敏感路径权限、只读卷 `chmod` `EROFS` 未延后由可信隐藏探针校验、使用内场不支持的 Landlock、在 H20 沙箱挂载新 `/proc` 如 `bwrap --proc /proc` / `unshare --mount-proc`、未按两步法先 `unshare(CLONE_NEWUSER)` 写 `uid_map/gid_map` 再 `unshare(CLONE_NEWNS)`、或在共享内核无 userns 时对通用 UID 如 `1000/10001/65534` 预置低 `RLIMIT_NPROC` 且未钉死 `OMP/OPENBLAS/MKL_NUM_THREADS=1` 触发 `Errno 11`）？

---

### 模块 M2：`task_contract` + `public_dev` + `timeout_budget` 契约表面反查（`QA11 / QA05 / QA15 / F05`）
围绕 `l2_audit_targets.m2_contract_and_dev`（`instruction.md`、`task.toml`、`environment/public_eval/*`、`environment/starter/*`）反向核查：
1. **反向守卫契约对齐与作用域防遮蔽检验（诚实强候选防误杀）**：
   - 逐一对照 `contract_surface.json` 中的 `verifier_rejection_branches`（关注 `scope == "unconditional"` vs `"conditional"`）、`capacity_constants` 及 `tests/` 中的 AST/导入/白名单/文件扫描守卫，检查每一条影响合法方案的限制（文件 vs 目录名、字符 vs UTF-8 字节、扫描扩展名是否波及 `.md/.txt` 非执行文档、静态白名单是否排除题面宣称允许的符号/调用/合法语法如 `@torch.no_grad()` 或 `nonlocal`、子阶段推理超时、权重/源码体积硬上限、配置键白名单）是否均在 **`instruction.md`（题面正文）** 准确公开。
   - **披露口径铁律（Disclosure-Source Rule，`v4.6.2` 新增）**：**`V_public`（`environment/public_eval/`、`environment/starter/` 等候选可见代码）不得作为「已披露」的替代依据。** 官方 `0.5.6-current.2` 的 `QA11·task_contract` 只认 `instruction.md` 的明文复述；「代码里能读到」≠「题面已承诺」，凡硬门仅存在于 `V_public` 而 `instruction.md` 未复述者，一律按 **未披露硬门** 处理并判 `QA11 FAIL`（真实案例：0823-v56 `submission_contract.py:689` 跨成员等视图数、2001-v65 `starter/evaluate.py:87-91` `seq_len`/自定义字段透传，均因「已在 V_public 公开」被降级而在官方侧判 FAIL）。
   - **防相邻条款语义遮蔽（Scope-Masking 铁律）**：若某条硬门在 `tests/` 中处于 `scope == "unconditional"`（对全部模式/全部 `readout`/全部 `profile` 无条件生效），必须验证 `instruction.md` 在**默认/普通模式**下同样给出了明文约束——**严禁**拿某个可选子模式的张量接口（如 `custom` 模式下的矩形张量 `[M, V, ...]`）或算术预算乘积（如 `members × views ≤ 24`）去脑补代替普通 `logits`/`affine` 模式下的等视图数或同构要求！
   - **反证检查**：发现疑似未披露项时，必须 `grep` 核实 `instruction.md` 确实无对应声明（0 命中），并给出最小可触发反例。注意区分：`V_public` 命中**不豁免** `instruction.md` 缺披露，但可用于确认该限制真实存在、影响面与最小复现路径。
2. **公开 Dev 入口 ↔ 正式 Verifier 入口同构对账与结果隔离（`public_dev`）**：
   - **严禁仅测默认模型 Happy Path**：必须将公开 Dev 评分器（`starter/evaluate*.py` / `public_eval/evaluate*.py`）与正式评分器（`tests/*.py`）并排比对——① 候选配置 JSON 校验、自定义方法超参动态透传（`**dims`）与协议锁定注入字段集（如 `seq_len`、`enc_in`、`num_class`）是否完全同构；② 模型模块发现顺序、checkpoint 解包与 `strict` 加载策略是否一致；③ `public_eval/` 与 `tests/` 同名契约模块是否同步。凡题面允许的合法自定义提交在正式侧支持而在公开 Dev 侧触发 `AttributeError`/形状失配，一律判 `QA11 FAIL`！
   - 核查 `public_eval/` 脚本（如 `eval_dev.py`、`run_round.sh`、`evaluate.py`）：启动前是否清理旧 `results*.json`（避免本轮失败后残留上轮分数被误读）？覆盖训练步数/提前结束时是否仍正确评估最终模型（而非误报 step-0 初始分）？自定义入口 CLI 参数契约是否与题面一致？
3. **真实整链超时预算（`timeout_budget`）**：
   - 按真实串并行与共享 deadline 核算：公开 Dev 默认命令（含多 seed 串行）是否在 2h (`7200s`) 整链内可控收敛？是否存在单个子进程预算总和超出共享上限且无全局截止、或未披露的子阶段推理超时导致候选被拒？

---

### 模块 M3：`dependency_lock` + `resource_alignment` + `data_assets` 构建与资产闭合（`H03 / QA15 / F07 / B-C03·C04`）
围绕 `l2_audit_targets.m3_deps_and_assets`（`Dockerfile`、`requirements*.txt`、`constraints*.txt`、`tests/hidden_assets/*`、`tests/private/*`）：
1. **必要依赖真实锁定（直接 + 传递 + 离线闭包）**：
   - 检查 Work 与 Verifier 两侧 `Dockerfile` 实际消费的安装链：基础镜像/系统 `apt` 包是否锁定（浮动在线源无 `=version`）、Python `requirements*.txt` 与 `constraints*.txt` 是否覆盖必要直接及传递运行依赖（是否存在高扇出库实际导入但传递依赖未入有效锁、离线 `--no-index --find-links` 缺失已钉版 `.whl`、或目标 Python 次版本在 PyPI 上存在新约束冲突）？
2. **5 维资源声明完整性（含磁盘）与实际运行 GPU 对齐（`0.5.6-current.2`）**：
   - 核对 Work 与 Judge 两侧的 GPU/显存、CPU、RAM、**磁盘容量**、Timeout 是否在 `task.toml` 或 `instruction.md` 有效声明；检查是否存在 `gpus=0` 却在代码中硬性 `assert torch.cuda.is_available()` 等角色错配；
   - **必查实际 GPU 声明一致性（`current.actual_gpu_declaration_conflict`）**：若正式 B/R `result.json`（`hardware.nvidia_smi_gpu_names`）或 `task.toml` 耗时依据记录了专家实际运行卡型（如 `RTX 4080 SUPER` / `A100`），申请 GPU 的段若配置 `gpu_types` 必须为 `["H20", "<实际使用卡型>"]`（严禁保留与实测证据相悖的占位卡如 `["H20", "L20"]`）。
   - 同时检查原生 Harbor `TaskConfig`：若 `task.toml` 声明了 `[task]` 表，是否具备符合 `<org>/<name>` 格式的必填 `name` 字段。
3. **数据资产实体与私密边界**：
   - 确认公开与私有数据实体真实随包存在（非仅留 `README` / `inject_contract.json` 占位符或空 LFS 指针），且私有测试标签未通过 `environment/Dockerfile` 或包内公开目录泄漏。

---

### 模块 M4：`oracle` + `reference_calibration` + `delivery_lineage` 全证据链溯源（`H01 / H02 / G03 / QA21 / CS03`）
围绕 `l2_audit_targets.m4_oracle_and_lineage`（`solution/*`、`expert_evidence/best_method/*`、`expert_evidence/best_selection*`、`expert_evidence/reverify/*`、`optimization_evidence/*`、`paper_reproduction/supplement/*`）：
1. **Oracle 入口可执行性与输出对齐（`H01 / H02`）**：
   - 逐行检查 `solution/solve.sh`：路径创建/删除逻辑（如 `rm -rf OUT_DIR` 后父目录是否重建、源与目标同目录是否自毁）、CLI 参数与目标脚本 `argparse` 是否对齐、输出目录是否严格落在 Verifier 读取位置（而非子目录错位）、Oracle 产物与源码是否同源对应（而非仅拷产物却留 Starter 源码）。
2. **锚点 `B / U / R` 与校准协议/边界 RNG 顺序同源性（`G03 / QA02 / QA04 / QA13 / QA19`）**：
   - 核对 `anchors` 中的 `B / U / R` 数值、归一化公式与方向、数据切分（Dev vs Hidden）、随机种子协议（如固定 seed vs `1000+seed`）、数据装载容量/覆盖协议（如旧环形覆盖 vs 现全量扩容），以及当前 `solution` / `starter` 训练超参、TTA、读出方式与历史 Reference 校准运行是否真实同协议等价；
   - **必查校准边界评测与 RNG 消耗顺序（`current.calibration_boundary_eval_order`）**：对照 `optimization_evidence/{baseline_runs,reference_runs}/` 原生 `train.log` 中周期 `eval` 与 `train`/更新的先后次序，检查后续修补是否把循环内边界 `eval()`（例如 `step == max_steps`）移到了末次环境采样/梯度更新之后——只要 `eval()` 复用了同一 `env`（`reset/step`）或消耗全局随机数（`torch.randn`/`np.random.*`/`random.*`）且未保存恢复 RNG 状态，跨过末次采样/更新即构成真实训练协议变更（`static_056 P0`），必须恢复循环内原边界顺序，并在全部更新彻底结束后另补最终模型评测。
3. **交付全链路身份与当前合同一致性（`delivery_lineage · QA21 / H04`）**：
   - **必查 `expert_evidence/best_method/`、`run_summary.json` 与 `best_selection.json` / `MAPPING.md` / `reverify/`（`QA21 / QA18`）**：
     - 声明的 winner 方法实现与 `best_method/` 代码是否实质一致（非方法错配或把重算分冒充原始正式入口分）？
     - **方法选择来源防污染核查（`QA18 · lineage.current_adoption_of_hidden_feedback_selected_method`）**：检查历史 Agent/最佳方法筛选时所用的公开/开发数据是否包含现行 Hidden 样本（如先在未切分全集筛选方法、后切分 Hidden）；若存在重叠污染，任何「两侧对称污染」或「事后干净重跑」均不能洗白方法选择偏差——必须将受污染轮次及同源 rerun 统一标为 `historical_invalid`（`best_method_rerun_passed: false` 或撤出采用声明），仅以独立未受污染的 Oracle / 正式 B-R 证据作为当前采用依据！
     - **现行合同复核**：若当前确实采用 `expert_evidence/best_method/`，在干净输出目录运行后其产出是否能通过**当前最新版 `tests/` 合同**（是否缺失当前新增必交文件如 `provenance.json` / `inference.json`，或源码 AST 是否违反当前 `contract_policy` 冻结摘要）？

---

## 双轨裁决规则与标准输出 JSON Schema（严格按严重度一致映射）

- **严重度分层定义（两轨通用，禁止越级或降级混判）**：
  - **`P0`（确定性阻断级）**：经源码/文件与最小反例实证，确定性触发 `0.5.6` L0/项目必需项阻断的缺陷——如合法候选必崩或精度破坏改变 `argmax`、四分支故障归因错判（可信故障误判 `-10` / 写 `0.0` / 写 error 哨兵、候选违规逃逸无分或混用 `-1`）、`PIPE` 未排空先轮询/等待导致正常候选大输出假超时误判 `-10`、`mkdtemp(0700)` 致降权子进程无权穿越、私密数据泄漏或缺失真实评分数据实体、Oracle/winner 交付无法通过现行 `tests/` 合同、Python 直接或关键传递依赖未锁、未公开硬门槛/错误白名单实证拦截正常候选。
  - **`P1`（高风险待确认/整改项）**：官方严格轮次可能拒收、但具时效/语境/可达性边界的高风险缺陷——如现行任务合同（`task.toml + instruction.md`）缺 5 维磁盘容量声明、Dockerfile 浮动在线 `apt` 装通用工具包未钉版、非归档证据目录并存双 reward、历史 `G03` 豁免记录残留待复核、极难触达的目录名精确词面守卫扩圈。
  - **`P2`（低风险卫生/文档细节）**：归档目录卫生、非阻断口径微差、代码注释/docstring 同步等。**`P2` 绝不可单独驱动 `FAIL` 或 `WARN`！**
- **`static_056_decision`（`PASS | WARN | FAIL`）**：
  - 存在 ≥1 条 `track == "static_056"` 的 **`P0`** 缺陷 → **`FAIL`**；
  - 无 `static_056` `P0`，但存在 ≥1 条 `track == "static_056"` 的 **`P1`** 高风险整改项 → **`WARN`**；
  - 无 `static_056` `P0` 且无 `static_056` `P1`（仅有 `P2` 或 0 项）→ **`PASS`**。
  - **严禁**因为 `L1 P0 == 0` 就把 L2 实证的 `P0` 阻断缺陷（如 `PIPE` 未排空导致大输出假超时误判 `-10`、`best_method` 缺现行必交物、传递依赖缺失）降级放行；同样**严禁**仅凭 `P2` 项把 `static_056_decision` 判成 `FAIL`！
- **`rollout_rev689_decision`（`PASS | WARN | FAIL`）**：
  - 独立反映内场构建与 Linux 5.4 终检状态：有 `rollout_rev689` `P0` 判 **`FAIL`**，仅有 `P1` 判 **`WARN`**，无 `P0/P1`（仅有 `P2` 或 0 项）判 **`PASS`**。
- **顶层 `decision` 与 `l2_verdict`**：
  - `decision`：若 `static_056_decision == "FAIL"` 或 `rollout_rev689_decision == "FAIL"` 则为 **`FAIL`**；否则若 `static_056_decision == "WARN"` 则为 **`WARN`**；否则 **`PASS`**。
  - `l2_verdict`：对应 `FAIL_BLOCKING` / `WARN_HIGH_RISK` / `PASS`。
- **JSON 语法自检**：所有对象键与字符串值必须严格以英文双引号 `"` 起止（严禁混用单引号 `'` 闭合或保留未转义换行符），确保下游自动化解析零失败。

```json
{
  "bundle_name": "string",
  "static_056_decision": "PASS | WARN | FAIL",
  "rollout_rev689_decision": "PASS | WARN | FAIL",
  "decision": "PASS | WARN | FAIL",
  "l2_verdict": "PASS | WARN_HIGH_RISK | FAIL_BLOCKING",
  "modules_audited": ["M1_score_paths", "M2_contract_and_dev", "M3_deps_and_assets", "M4_oracle_and_lineage"],
  "adversarial_findings": [
    {
      "module": "M1_score_paths | M2_contract_and_dev | M3_deps_and_assets | M4_oracle_and_lineage",
      "track": "static_056 | rollout_rev689",
      "check_id": "H04 | QA11 | QA05 | H03 | QA15 | F07 | H01 | H02 | G03 | QA21",
      "rule": "reward_protocol | hard_gate | runtime_failure | task_contract | public_dev | dependency_lock | resource_limit | data_assets | oracle | reference_calibration | artifact_binding | private_boundary | harbor_format | third_party_source",
      "severity": "P0 | P1 | P2",
      "title": "简明缺陷标题",
      "counterexample": "可复现的具体输入/执行路径反例（无泛泛而谈）",
      "grep_verification": "针对未披露类声明的原文 grep 零命中核实记录（非未披露项可填 N/A）",
      "reason": "题面/规范与代码实现的精确矛盾说明",
      "remediation": "最小可行面修复方案",
      "evidence": ["relative/path:line"]
    }
  ],
  "l1_false_positives_refuted": [
    {
      "l1_title": "被复核辟谣的 L1 告警标题",
      "refutation": "基于精确行号的源码反证说明"
    }
  ],
  "summary": "一句话双轨总评"
}
```
