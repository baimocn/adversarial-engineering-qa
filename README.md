# adversarial-engineering-qa (v3.2)

对 AutoResearch / Harbor 题包做交付前独立静态质检的 skill。核心设计是将复杂的工程判断拆解为 **`[M]` 确定性机械切片 → `[S]` 小模型二元原子决策 → `[M]` 内场格式强校验**，让轻量模型也能稳定、零过拟合地完成高质量审核。

## 核心架构：为什么是 `[M] → [S]` 双层拆分

历次盲测与真实返修证明了两个极端都走不通：
- **纯脚本规则（v2.7/v3.0）**：把已知缺陷写成 if-then 正则，新题换个变量名就漏检（如字符 vs 字节口径缝 0 线索），遇到注释/多容器又批量误报。
- **纯散文原则（v3.1 初版）**：让小模型自己在 300MB 题包里找边界和做多跳综合判断，极易出现三类失误：① 盲扫 `evidence` 大目录超时；② 漏看 `Dockerfile COPY` 进候选镜像的 `environment/public_eval/` 而误报「未公开限制」（F1/F3）；③ 分析对代码却把 L0 阻断缺陷降级写成「建议」。

**v3.2 的解法**：用 Python AST 与集合运算把「该看哪里、公开侧已有什么」100% 机械算准，再把语义判断收窄为每个节点只需答 Yes/No 的原子决策树：

```
受检包 (.zip 或目录)
  │
  ▼ [M] scripts/extract_worklist.py（纯 stdlib 只读切片，不产 PASS/FAIL）
  ├── 00-scope-and-map.md       S0 导出 V_public(候选可见集) / T_trusted(真实评分链，自动剔除单测)
  ├── 01-contract-workpack.md   AST 抽取拒绝谓词 → 自动豁免 V_public 同构镜像 → 残余 Rxx + 单位口径对
  ├── 02-replicas-workpack.md   依赖锁同/跨镜像差值 + 历史双 reward 1e-12 容差与撤销声明定位
  └── 03-attribution-workpack.md 全量 except / write_reward / subprocess 归因工作单
  │
  ▼ [S] references/08-原子决策树.md（小模型逐行答 Yes/No，DT-5 锁死阻断定级）
  ├── assertions.md             双向契约核对落盘表
  ├── findings.json / .md       实锤缺陷（原文证据 + 具体触发输入 + 最小修复）
  └── report.md                 二态结论（通过 / 不通过）+ 覆盖范围 + 平台待验证
  │
  ▼ [M] scripts/check_align.py（13 rule + 官方 90 check_id + 定位符强校验）
  └── FAIL=0 即可直接投递 0.5.6 内场报告结构
```

## 目录导航

```
SKILL.md                         审阅主入口（五步闭环流程）
references/
  08-原子决策树.md                ★ 小模型实操核心：DT-1A/1B/2/3/4 + DT-5 定级硬闸门
  内场对齐规范.md                  0.5.6 内场字段规范（13 rule / 官方 90 check_id 路由速查）
  07-克制.md                      十条「什么时候不认定」与校准纪律
  01-审查原理.md                  缺陷的四个生成器与判据四层
  02-怎么读一个包.md              阅读顺序、接受集合比对与覆盖率自检
  03-副本比对.md                  六组高价值副本与单点修补陷阱
  04-归因.md                     三分类、四个清单与五个高频误判点
  05-历史资产审计.md              历史双落点与记录兼容前置条件
  06-输出与自检.md                二态结论、部分审阅与反模式清单
  appendix-缺陷速查.md            26 个历史缺陷族（事后查漏用，非审阅方法）
scripts/
  extract_worklist.py            ★ v3.2 通用机械切片器（支持 --zip 流式或 --root 目录）
  check_align.py                 0.5.6 内场对齐校验器（含官方 90 项 check_id 词表校验）
  gate30.py                      补充机械线索扫描（仅产线索，不下结论）
calibration/                     四包校准与双消融实证记录
official/                        官方 autoresearch-unified-qa 只读参考底座
```

## 快速开始

```bash
# 1. 机械切片（直接读 ZIP，无需落盘解压 GB 级权重，约 1-2 秒出齐四份工作单）
python3 -I scripts/extract_worklist.py --zip /path/to/pkg.zip --out-dir /path/to/qa_out/prep

# 2. （可选）补充跑 gate30 历史机械线索（已解压目录时可用）
python3 -I scripts/gate30.py --root /path/to/unpacked_pkg --auto-profile

# 3. 按 SKILL.md + references/08-原子决策树.md 逐项完成 [S] 判读后，强校验内场格式
python3 -I scripts/check_align.py /path/to/qa_out/findings.json
```

## 实证校准汇总（4 个平台 PASS 真题包 + 缺陷消融）

| 题包 | 总文件 | `T_trusted` 评分链 | 原始拒绝点 → `V_public` 自动豁免 → 待 `[S]` 判读 | 关键实证效果 |
|---|---:|---:|---|---:|
| `auto0340 v35` | 1,563 | 13（剔除 13 个非评分脚本） | 59 → 7 → **51** | 自动揪出 `MAX_FROZEN_SOURCE_CHARS/BYTES` 口径对 + 历史 `4.16e-7` 差值及 3 份撤销声明 |
| `auto0823 v53` | 352 | 5（剔除 `qa05_regression.py` 等 3 个） | 140 → **126** → **14** | **机械消除 F1/F3 公开同构误报（90% 降噪）**，`R04` 直接暴露 `for name in dirs` 调 `_is_private_name`（真缺陷 F2） |
| `auto2001 v61` | 1,120 | 9 | 78 → 4 → **69** | 准确捕获单位口径对与 2 处历史 reward 对照，同镜像依赖冲突 = 0 |
| `auto2768 v33` | 1,290 | 3（剔除 `test_contract_guard.py` 等 2 个） | 37 → 0 → **37** | 纯 CPU 评分链精准收敛至 3 个文件，同镜像依赖冲突 = 0 |

## 历史文件说明

`AUDIT_v2.6.md`、`AUDIT_v2.7.md`、`AUDIT_v3.0.md` 及 `scripts/` 下带非活动桩头的旧脚本为 v2.x/v3.0 演进记录与回归测试兼容层，不作为当前审阅入口。
