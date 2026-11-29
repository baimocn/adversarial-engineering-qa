> **非活动历史文件（aeqa 3.1 起）**
> 本文件是演进记录，不属于当前审阅路由、不作为判据。
> 当前入口见 [SKILL.md](SKILL.md)。v3.0 的教训：把已知缺陷翻译成 if-then 检查
> 只能防住踩过的坑，且脚本直接下结论会造成误报和越界认定。

# aeqa v3.0 重构审计（2026-11-29）

## 为什么必须重构：v2.7 严重过拟合 2768

**实测证据**（用 4 个平台已 PASS 的包验证）：

| 题 | 平台结论 | v2.7 gate | 误报 |
|---|---|---|---|
| 0340 v35 | ✅ PASS | ❌ FAIL | **13 个 blocking** |
| 2001 v61 | ✅ PASS | ❌ FAIL | **16 个 fail** |
| 0823 v53 | ✅ PASS | （结构不同，同样 FAIL） | — |
| 2768 v33 | ✅ PASS | ✅ PASS | 0 |

**根因三层**：
1. `config/profiles/default.json` 的常量全是 2768 专属（`"Staged numerical modules are stricter"`、`contract_policy.json`、`best_method_selection.json`）
2. `public_contract()` 硬编码 `expected_modules = ["torch","torch.nn.functional","math"]` —— 0340/2001/0823 根本没有 `protocol.json` 的 staged 白名单
3. `best_method_*` 系列假设 2768 的目录结构 —— 其他题用 `optimization_evidence/reference_runs`（0340/2001）或 `expert_evidence/best_method`（0823）

**结论**：v2.7 是「2768 专用检查器」，不是通用 skill。

## v3.0 的核心改动

### 1. Profile 参数化（架构级）
- 每题一个 profile：`config/profiles/{auto0340,auto2001,auto0823,auto2768,default}.json`
- profile 声明：`applicable_rules` / `not_applicable_rules` / `not_applicable_reason` / `checks`
- gate 只跑 applicable；not_applicable 输出 **skipped（不计 fail）**
- `--auto-profile` 按 `detect_markers` 自动识别

### 2. 多形态识别（消除 2001/0823/2768 兼容性误报）
| 语义 | 0340 形态 | 2001 形态 | 0823/2768 形态 |
|---|---|---|---|
| 无分退出 | `return 5/6/7/8` | `sys.exit(3)` / `TrustedInfraError` | `_emit_infra_noscore` + `return 2` / `TRUSTED_FAULT_CODES` + `NOT_READY` |

v3.0 全部识别，不假定单一实现。

### 3. code_only 用 AST+tokenize 混合
- tokenize 剔 COMMENT 行
- AST 定位 docstring（body[0] 的裸字符串）
- 修复了「注释里的 `reward=-1.0` 被当作真实门」的误报

### 4. 新增 10 个检查函数
`dependency_lock` / `apt_offline_or_pinned` / `offline_deb_manifest_consistent` /
`base_image_digest_pinned` / `resource_disk_declared` / `resource_instruction_mirrors` /
`source_size_contract_aligned` / `ckpt_size_contract_aligned` /
`historical_reward_consistent` / `nop_reward_authority_declared`

### 5. 规则集从 18 → 27 条
新增覆盖 v2.7 遗漏的缺陷族：依赖锁、资源声明、容量口径、历史双落点、NOP 权威、pipe 死锁、混合 dtype、int64 精度、可信启动失败、父环境故障、快照 I/O。

## 校准结果（双向）

### 正向：4 个平台 PASS 包 → 全部 PASS（零误报）
```
0340 v35  PASS  (pass=19 fail=0 manual=2 skipped=1)
2001 v61  PASS  (pass=17 fail=0 manual=0 skipped=2)
0823 v53  PASS  (pass=10 fail=0 manual=0 skipped=1)
2768 v33  PASS  (pass=6  fail=0 manual=0 skipped=8)
```

### 反向：v34（平台 FAIL 2 项）→ 精准命中
```
✗ historical_reward_consistent  历史双落点差 4.158e-07 未声明撤销  ← 平台 CS03
✗ nop_reward_authority_declared NOP 目录未声明权威                  ← 平台 CS03
```

## 与官方 skill 的关系

| 层 | 来源 | v3.0 的角色 |
|---|---|---|
| 规则底座 | `official/autoresearch-unified-qa`（0.5.0-current.1，90 项，sha256 `5359339439…`） | **权威，不推翻** |
| 覆盖口径 | 平台报告 `0.5.6-current.1` | 对齐 |
| **增量** | **25 份真实报告（4 题 × 多轮）** | **v3.0 的贡献：把 0.5.6 的 90 项中可静态判定的部分实现为代码检查** |

## 诚实边界

1. **只覆盖可静态判定的子集**：90 项中约 27 项已实现检查，其余（QA17 汇总、T01/T02 轨迹、CS05 responses 计数）需运行时或主观审阅
2. **profile 需随题更新**：新题需先写 profile（`detect_markers` + `applicable_rules`）
3. **不替代官方 skill**：v3.0 是**预检工具**，最终结论以平台 unified-qa 为准
4. **2768 的 best_method_* 规则尚未实现**（v2.7 有，v3.0 暂时标 skipped）—— 这是已知缺口
