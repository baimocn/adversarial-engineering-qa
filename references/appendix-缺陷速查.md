# 附录 缺陷速查（查漏用，不是审阅方法）

> 来源：25 份真实 0.5.6 质检报告，26 个缺陷族，按频次降序。
> **用法**：先按 SKILL.md 的三步审完，再用这张表对照"有没有漏掉同类"。
> **不要反向用**——拿着表去找坑，只能找到表里的坑。

## 按生成器归位

### 生成器一：声明 ↔ 兑现（15 族）

| 族 | 频次 | 声明在哪 | 兑现点在哪 | 典型缝 |
|---|---|---|---|---|
| `reward_protocol` | 31 | `task.toml [submit].reward_file`、题面 | `test.sh` / 评分器写 reward 的位置 | 双落点、多键、非有限值、先写分后写诊断 |
| `task_contract` | 21 | 题面所有数字/禁令/白名单 | guard 的常量与判断 | 单位（字符 vs 字节）、漏项、反向、隐藏上限 |
| `oracle` | 17 | 题面"可解"承诺 | `solution/solve.sh` | 入口不可调用、依赖 Hidden、与 Reference 不同协议 |
| `reference_calibration` | 13 | 题面/证据声明的标定 | 实际跑分记录 | 锚点代码版本不可核、协议变了没重跑、用等价性论证代替 |
| `artifact_binding` | 9 | `task.toml artifacts` | 评分器实际读取路径 | 路径不一致、候选与分数不对应 |
| `hard_gate` | 6 | 题面罚分规则 | `-10` 的触发条件 | 诊断先于分/分先于诊断、误罚可信故障 |
| `public_dev` | 4 | 题面承诺公开 Dev | 实际目录/工具 | 承诺了但不存在、不可用 |
| `resource_limit` | 2 | `task.toml` 资源声明 | 实际需求 | 缺 `storage_mb`、GPU 类型不兼容 H20 |
| `runtime_failure` | 2 | 题面"能跑" | 实际执行 | 确定性的准备/执行故障 |
| `data_assets` | 1 | 题面声明的数据 | 包内是否存在 | 缺失/损坏 |
| `private_boundary` | 1 | "私有不可见" | Dockerfile COPY 边界 | 私有材料进 Work 镜像（含先 COPY 后 rm） |
| `third_party_source` | 1 | 平台源规则 | 实际安装链 | 用了非官方源 |
| `contract.undisclosed_capacity_limits` | 1 | 题面"无隐藏上限" | 代码里的容量常量 | 有更紧的口径 |
| `current.resource_disk_undeclared` | 1 | 资源合同 | `[environment]`/`[verifier.environment]` | 磁盘未声明 |
| `current.adopted_method_missing_provenance` | 1 | "采用了外部方法" | `provenance.json` + `run_id` | 缺失或未绑定 |

### 生成器二：副本漂移（5 族）

| 族 | 频次 | 副本 | 典型漂移 |
|---|---|---|---|
| `dependency_lock` | 5 | requirements / constraints / Dockerfile / 离线索引 | 版本冲突、闭包不全、apt 未钉 |
| `historical.reward.dual_output` | 1 | `reward.json` / `reward.txt`（历史归档） | 值差 4e-7，超 1e-12 容差 |
| `auto0340.work_unzip_pin_absent` | 1 | unzip 的 pin 只在一处 | 补了 requirements 没补 constraints |
| `auto0340.work_judge_pyyaml_conflict` | 1 | PyYAML 与 unzip 的版本约束 | 单点改一侧造成自相矛盾 |
| `g03.current-reference-training-protocol-changed` | 5 | 当前实现 vs 历史跑分版 | 协议变了，历史标定失效但未重跑 |

### 生成器三：归因（4 族）

| 族 | 频次 | 位置 | 典型错法 |
|---|---|---|---|
| `current.trusted_fault_attribution` | 6 | 所有 `except` / 退出码 | 可信故障写成 `-10` 或 `0` |
| `current.hard_gate.helper_before_binding` | 5 | `-10` 分支 | 先写分，诊断失败留下假分 |
| `auto0340.trusted_probe_infra_penalized` | 1 | 探针/检查脚本 | 可信探针失败被记候选惩罚 |
| `current.trusted_infer_bootstrap_api` | 1 | 推理入口 | 用了不存在的 torch API |

### 数值精度（2 族，属生成器一的特殊情形）

| 族 | 频次 | 问题 |
|---|---|---|
| `current.auto2001.mixed_dtype_argmax_loss` | 6 | 一行浮点就丢弃整批整数 → 逐行处理 |
| `current.auto2001.candidate_weights_misclassified` | 4 | 全零权重被当 infra → 应判候选 FORMAT_ERROR |

### 生成器四：历史（已并入上面）

历史相关：`historical.reward.dual_output`、`g03.current-reference-training-protocol-changed`、`current.adopted_method_missing_provenance`。

## 反向索引：症状 → 生成器

看到一个现象，先判断它属于哪个生成器，再决定用哪份方法论：

| 现象 | 生成器 | 去看 |
|---|---|---|
| 题面说的和代码做的不一样 | 一 | `02-怎么读` + 生成器一的四类缝 |
| 两个文件里同一个数不同 | 二 | `03-副本比对` |
| 某个错误被罚了不该罚的 | 三 | `04-归因` |
| 历史记录和当前对不上 | 四 | `05-历史资产审计` |
| 作者说修好了但平台说没修 | 二 | 单点修补，查所有副本 |
| 同一个题反复返修 | 二 | 每轮只修被点名的一处 |

## 高危区（按失败频次）

出结论前**额外确认**这些位置：

1. `test.sh` 清理旧 reward 了吗？
2. 所有 reward 写入点是三分类吗？
3. `requirements` / `constraints` / `Dockerfile` / 离线索引四处的版本一致吗？
4. `[environment]` 和 `[verifier.environment]` 都有 `storage_mb` 吗？
5. 题面的每个数字/白名单项，代码里都有对应执行点吗（且口径相同）？
6. 所有 `except` 都区分了候选与可信吗？
7. 历史目录里有没有 reward 双落点？
8. 申请豁免前，前置条件自检了吗？

## 声明

这张表**只是历史沉淀**。新题会有表外的新坑——那些坑不在任何清单里，只能靠三步审出来。**如果只能记住一件事：按生成器审，不按清单审。**