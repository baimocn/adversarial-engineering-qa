# 消融实证：脚本能扫出什么、扫不出什么

## 实验

取 0340 v35（平台已 PASS）的 `expert_evidence/nop_trial/README.md`，
把其中所有「已撤销 reward.txt 正式落点」的声明**全部撤掉**，
模拟回 v34 被拒时的状态。两个版本只差措辞，reward.json / reward.txt 的
字节完全相同（`-9.641584358476253e-05` vs `-0.000096`，差 4.1584358476253e-07）。

## 结果

| 版本 | gate30 输出 |
|---|---|
| v35（已修，有撤销声明） | 线索=0 |
| 消融（撤销声明被删） | **线索=2**：`historical_reward_consistent` + `nop_reward_authority_declared` |

扫出的内容：
```
! [historical_reward_consistent] 历史 reward 双落点不一致且未声明撤销（1 处）:
  [('expert_evidence/nop_trial/verifier', -9.6e-05, -9.641584358476253e-05, 4.1584358476252534e-07)]
```

## 结论

脚本能做的：算出差值、判断超容差、发现"没有撤销关键词"。

脚本**不能**做的：判断某句话是否**构成**正式落点声明。
消融过程中我发现，即使把"非正式落点"改成"另一正式落点"，
只要 README 别处还留着 5 处撤销声明，脚本仍会判"已声明撤销"——
因为它是关键词匹配，不懂句子结构。

**这正好证明脚本只能出线索。** 判"这个措辞是否构成正式声明"只能在语义层做，
必须由审阅者读原文判断。

## 复现

```bash
# 修复版（0 线索）
python3 -I gate30.py --root <0340-v35 解包> --auto-profile

# 消融版（2 线索）
python3 -I gate30.py --root <把 README 换成 消融版 的副本> --auto-profile
```
