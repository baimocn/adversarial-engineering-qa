# official/ 官方 skill 只读参考副本

本目录是官方发布的 skill 原件（只读，用于对照判据来源），**不是本 skill 的规则底座**。

## 用法

- 查某个判据的官方原文 → 看 `autoresearch-unified-qa/references/current-standard-policy.md`（唯一当前标准，86 行）
- 查 90 项编号与职责 → `autoresearch-unified-qa/references/standard-coverage.md`
- 查工程六组审法 → `autoresearch-unified-qa/references/engineering-review.md`（46 行）
- 查读法要求 → `autoresearch-unified-qa/references/automation-review.md`（25 行）

## 不要做的事

- **不要把它当作本 skill 的 SKILL.md**。本 skill 的审阅方法在仓库根目录 `SKILL.md`，它比官方更通用（不限 0.5.x 版本），也更强调"判断在审阅者"。
- **不要在没有平台新版本时改动这些文件**。它们是原件；官方更新时整目录替换。
- **不要把小模型指向这里当前提**。2.1MB 的原文拷贝会让它误以为规则来源在此。规则来源是 `SKILL.md` + `references/01..06`。

## 版本

见各子目录内的版本说明。`autoresearch-task-qa-legacy-waiver` 与
`autoresearch-baseline-quality` 为历史 skill，仅供对照，不是当前标准。
