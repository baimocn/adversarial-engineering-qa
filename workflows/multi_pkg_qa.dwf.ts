/**
 * ZCode Deterministic Workflow (.dwf.ts): Multi-Package AutoResearch Deep QA (v4.1)
 * Orchestrates L0 official inner engine + L1 5 outer deterministic gates + L2 strong-model adversarial audit.
 */
export default {
  name: "autoresearch-multi-package-qa",
  version: "4.1.0",
  description:
    "对一个或多个未提交 AutoResearch 题包执行 L0 官方内层 + L1 五大硬闸门并发扫描 + L2 主力强模型三视角对抗精审，支持循环收敛。",
  inputs: {
    packages: {
      type: "string[]",
      required: true,
      description: "待检题包路径列表（.zip 或目录）",
    },
    outDir: {
      type: "string",
      default: "./reports/_local_qa",
      description: "报告与看板输出目录",
    },
    skillDir: {
      type: "string",
      default: ".agents/skills/adversarial-engineering-qa",
      description: "adversarial-engineering-qa 安装目录（支持环境变量 AUTORESEARCH_QA_DIR 覆盖）",
    },
  },
  steps: [
    {
      id: "l0_l1_batch_gates",
      type: "shell",
      title: "Phase 1 · L0 官方底座与 L1 五大硬闸门并发速筛",
      command:
        'SKILL_DIR="${AUTORESEARCH_QA_DIR:-{{skillDir}}}"; [ -d "$SKILL_DIR" ] || SKILL_DIR="$HOME/.agents/skills/adversarial-engineering-qa"; python3 "$SKILL_DIR/workflows/qa_loopctl.py" batch {{packages}} --out-dir "{{outDir}}" --keep-prepared',
      continueOnError: true,
    },
    {
      id: "l2_strong_model_audit",
      type: "agent",
      title: "Phase 2 · L2 主力强模型三视角对抗精审（禁用轻量小模型）",
      modelTier: "strong",
      prompt: [
        "读取 {{outDir}}/batch_gate_dashboard.json 以及各题包子目录中的 qa_gate_report.json 与 contract_surface.json。",
        "严格遵循 adversarial-engineering-qa Skill 的 references/adversarial-prompts.md，对每个题包在解包目录 _work/uqa_prepare/inspection/source 上执行视角 A（诚实候选误杀 QA11，含 capacity_constants 对账）、视角 B（刷分绕过 QA09/H04）、视角 C（Oracle 与锚点诚实度 H02/G03/CS03）精审。",
        "严禁省略行号或反例；完成后清理 _work 临时目录并将合并看板更新至 {{outDir}}/multi_package_qa_dashboard.md。",
      ].join("\n"),
    },
  ],
};
