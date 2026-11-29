---
name: adversarial-engineering-qa
description: "对 AutoResearch/Harbor 题包做交付前独立静态质检（v3.2 双层决策架构）：先用机械切片器导出候选可见集、真实评分链、双向契约谓词、多副本差值与异常归因表，再按二元原子决策树逐项判读，产出可直接投递 0.5.6 内场规范的 findings 与二态结论。只读审阅，绝不执行受检代码。"
metadata:
  version: "3.2.0"
agent_created: true
---

# Adversarial Engineering QA (v3.2)

本 skill 将复杂的工程质检拆成**「`[M]` 确定性机械切片 → `[S]` 小模型二元原子决策」**两层，审阅四类与具体历史题目无关的缺陷生成机制：

1. **声明 ↔ 兑现（含反向「超额」与「口径缝」）** —— 题面/配置承诺的，代码执行了吗？代码拒绝/罚 `-10` 的条件，候选可见契约（`instruction.md + V_public`）披露了吗？
2. **事实 ↔ 副本** —— 同一依赖版本、正式 reward 落点、路径、预算阈值散落在多处，它们一致吗？
3. **错误路径 ↔ 归因** —— 每个异常/非零退出/写分分支，故障源准确归位到「候选违规 `-10` / 可信侧故障无分退出 / 平台待验证」了吗？
4. **历史资产与豁免前置条件** —— 历史归档是否存在未撤销的双 reward 落点或违反前置条件的兼容豁免申请？

**不要按历史缺陷清单去套**——清单只能防住踩过的坑；按切片工作单走完原子决策树，新题的新坑也无处遁形。

## 不可让渡的三条铁律

- **只读**：严禁 `import`、执行、安装受检包内任何代码或反序列化权重；仅允许运行本 skill `scripts/` 下的自带只读脚本。
- **可达性**：没有「具体 `file:line` 原文 + 具体触发输入/状态 + 错误链」的，一律不认定为阻断缺陷。
- **诚实边界**：没读完核心范围就输出「质检未完成」（质检方责任），绝不编造「已通读」，也绝不把平台实跑项（镜像构建后实际体积、到卡、12h 稳定性）判成作者缺陷。

---

## 标准执行流（五步闭环，专为小模型防呆设计）

### 第 0 步：`[M]` 运行机械切片器，锁定身份并生成 `scope.md`

**在读任何受检文件之前**，先在包外空目录运行 `extract_worklist.py`（直接支持 `.zip` 流式只读或解压目录，几秒内完成，无需手动遍历百兆证据目录）：

```bash
python3 -I scripts/extract_worklist.py --zip /abs/path/to/pkg.zip --out-dir /abs/path/to/qa_prep
# 或针对已解压目录：
python3 -I scripts/extract_worklist.py --root /abs/path/to/pkg_dir --out-dir /abs/path/to/qa_prep
```

脚本自动生成四份确定性底稿（**只产工作单，不下结论**）：
- `00-scope-and-map.md`：SHA-256 身份、压缩包越界/软链检查、`V_public_code`（Dockerfile `COPY` 进 Agent 镜像的公开代码集）、`T_trusted`（从 `test.sh` 追踪出的真实评分链，已自动剔除 `qa05_regression.py` 等非评分单测脚本）、`H_history` 体积分布。
- `01-contract-workpack.md`：已自动豁免 `V_public` 同构代码镜像后的残余拒绝谓词表 `R01..Rnn`、同词干异单位口径对（如 `CHARS` vs `BYTES`）、`T_trusted` 常量表、题面正向断言表 `A01..Amm`。
- `02-replicas-workpack.md`：同镜像/跨镜像依赖差值、正式 reward 清理检查、历史双 reward 目录 `1e-12` 容差核算与邻近撤销声明索引、资源与超时对照表。
- `03-attribution-workpack.md`：全部 `except` 分支（预标 `BROAD→PENALTY` 与 `READS_STDOUT` 高危线索）、reward 写入点与 `subprocess` 调用清单。
- `04-platform-rollout-workpack.md`：对齐《返修指引》`rev 689` 全部 16 条（多份 `task.toml`、`docker_image`、Compose、BuildKit secret、Ubuntu 时间快照、内场 `5.4` 内核 Landlock/`unshare -Ur`、CUDA `12.2`、单键 `reward.json`、CPU 规格、题面 `3σ` 残留）。详见 [references/09-平台最新政策与终检口径.md](references/09-平台最新政策与终检口径.md)。

随后先读 `00-scope-and-map.md`，在报告目录写下 `scope.md`（明确本次是整包审阅还是指定切面部分审阅、必读文件列表、明确不逐行遍历的大体积归档目录及原因），再进入下一步。

### 第 1 步：`[S]` 双向契约核对（走 `DT-1A` 与 `DT-1B`）

打开 `01-contract-workpack.md`，配合通读 `instruction.md`、`task.toml` 与 `T_trusted` 源码，严格按 [references/08-原子决策树.md](references/08-原子决策树.md) 的 **`DT-1A` / `DT-1B`** 逐项落盘到 `assertions.md`，状态仅限五种：`一致` / `缺兑现点` / `口径不同` / `超额` / `待核`。

- **防「口径缝」（`DT-1A`）**：重点检查工作单 B 节标出的同词干多单位常量（如题面承诺字符上限 `CHARS`，代码是否用等值字节 `BYTES` 误卡 UTF-8 中文注释）以及集合/白名单数量是否逐项相等。
- **防「超额」与防「公开侧漏查误报」（`DT-1B`）**：
  - `extract_worklist.py` 已把 `tests/` 与 `environment/public_eval/` 同构的拒绝逻辑机械豁免（消除 F1/F3 型系统性误报）。
  - 对残余每条 `Rxx`，必须依次核对：(1) 是否触发候选 `-10`/拒绝；(2) `instruction.md` 是否已声明且作用对象范围一致（特别留意辅助函数 docstring 写 `"file's name"` 但外层循环是 `for name in dirs` 这类对象扩圈，如 0823 真缺陷 F2）；(3) **`V_public_code` 公开侧代码是否已披露**。只有题面与 `V_public` 均未披露、且合法提交可达时，才判定为 `超额`（`QA11`，`L0`）。

阅读顺序与覆盖率自检见 [references/02-怎么读一个包.md](references/02-怎么读一个包.md)。

### 第 2 步：`[S]` 多副本与历史资产核对（走 `DT-2` 与 `DT-4`）

打开 `02-replicas-workpack.md`（需要时可辅以 `python3 -I scripts/gate30.py --root <目录> --auto-profile` 补充机械线索），按 **`DT-2` / `DT-4`** 逐项判定：

- **依赖锁**：区分「同镜像内 `requirements` ↔ `constraints` 冲突/未钉死」（必判 `H03` `L0`）与「Agent vs Separate Verifier 跨镜像不同版本」（仅在破坏移交产物反序列化时判缺陷）。
- **历史双 Reward 落点**：工作单已算出 `abs_diff` 与 `1e-12` 容差布尔值。超容差时回读邻近 `README.md`/`verdict.json`/`result.json`：已明确撤销 `reward.txt` 正式资格且保留原文件未改写分数的判合规留档；未撤销或强申双输出兼容的判 `CS03` `L0`。
- **G03 记录兼容前置条件**：声称 `historical_calibration_source_gap` 前，核查训练/评测协议是否发生实质变更；协议已变却用「数学等价」代替重跑的判 `G03` 阻断。详见 [references/03-副本比对.md](references/03-副本比对.md) 与 [references/05-历史资产审计.md](references/05-历史资产审计.md)。

### 第 3 步：`[S]` 错误路径归因核对（走 `DT-3`）

打开 `03-attribution-workpack.md` 与 `tests/test.sh`，逐个核对异常分支、写分点与退出码：

- `try` 块混合可信侧 I/O（私有资产/`env.reset`/`env.step`/磁盘满）与候选解析并统一判 `-10` ⇒ 结构性归因缺陷（`H04` `L0`）。
- 免责 `infra` 分支读取候选可写流（子进程 `stdout`/`stderr`、候选文件、无父进程背书的 `rc==124`）⇒ 伪造免责后门（`QA06` `L0`）。
- 罚 `-10` 时先写正式 `reward.json` 后写诊断 ⇒ 假分风险（`H04` `L0`）。详见 [references/04-归因.md](references/04-归因.md)。

### 第 4 步：`[S→M]` 过克制清单与 `DT-5` 定级硬闸门，强校验内场对齐

1. 对照 [references/07-克制.md](references/07-克制.md)（十条不认定）剔除无可达触发链或纯运行预测项。
2. 对照 [references/08-原子决策树.md](references/08-原子决策树.md) 的 **`DT-5`（G3 阻断定级锁死）**：凡实锤误罚合法提交、放行硬违规、错归因可信故障或同镜像依赖/唯一 reward 违背的，**强制锁定 `blocking: true`（`L0`），严禁降级为建议**。
3. 按 [references/内场对齐规范.md](references/内场对齐规范.md) 生成 `findings.json`（封闭 13 `rule` + 官方 90 `check_id` + `evidence[]` + `current_standard`/`project_continuation`），并**强制运行格式校验器**：
   ```bash
   python3 -I scripts/check_align.py /abs/path/to/findings.json
   ```
   确认 `FAIL 0 项` 后，按 [references/06-输出与自检.md](references/06-输出与自检.md) 输出 `assertions.md`、`findings.md`、`report.md`（二态结论：**通过 / 不通过**，部分审阅则写「未发现该方面的缺陷」；审完重核输入包 SHA-256 未变）。

---

## 参考导航

- **实操必读**：[references/08-原子决策树.md](references/08-原子决策树.md)、[references/09-平台最新政策与终检口径.md](references/09-平台最新政策与终检口径.md)、[references/内场对齐规范.md](references/内场对齐规范.md)、[references/07-克制.md](references/07-克制.md)
- **原理深读**：[references/01-审查原理.md](references/01-审查原理.md)、[references/02-怎么读一个包.md](references/02-怎么读一个包.md)、[references/03-副本比对.md](references/03-副本比对.md)、[references/04-归因.md](references/04-归因.md)、[references/05-历史资产审计.md](references/05-历史资产审计.md)、[references/06-输出与自检.md](references/06-输出与自检.md)
- **事后查漏（非审阅方法）**：[references/appendix-缺陷速查.md](references/appendix-缺陷速查.md)
