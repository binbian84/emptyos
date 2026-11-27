---
name: eos-composition-discovery
visibility: public
description: "Compare EmptyOS cross-app and cross-media handoffs through the reflective development SOP. Use when exploring 通感, 组合技能, source identity, or receipts with read-only evidence."
---

# EmptyOS 组合发现

先读 [协作 SOP](../../../docs/EMPTYOS-COMPOSITION-SOP.md) 的完整次第和交接表。要检查全站运行拓扑或整体健康时，用 `eos-architecture-review` 的对应模式；这里追踪用户实际穿过的交接。

1. 从用户要完成的动作逆查源码。打开生产者、注册入口、消费方和展示结果，再用最小隔离样本复现今天的路径。只有图边、函数名或事件名时，把该项留作待验证。
2. 固定用户目的，比较不同的 App、媒介或入口。对有歧义的交接，至少把正常、缺失或拒绝中最能区分的情形放进对照。尽可能试两条真实路径，保留各自的来源、版本、时钟、实际效果和使用权限。
3. 把暴露的断点与现成机制并排记录。对照直接调用、事件后回查、Replay 审核续跑、Workflows 业务分支、持久证据链接，列出换一种材料后能产生的具体组合。每个方向写出能证实和否定它的一次观察。
4. 把已测试、只读确认和仍属假设的结果分别标明。延续本项目时，从已配置的 Vault 读取 `10_Projects/emptyos-composition/`。本轮允许更新项目记录时，按原 A1–J6 编号更新组合台账，用轨道简报记录本轮结论和新分支。明确只读时，把这些发现留在回复中。

用户要求保持发散或只读时，停在证据、可复用机制和备选方向。只有交付范围得到授权时才转入 `eos-composition-delivery`。

## When not to use

全站运行拓扑或整体健康使用 `eos-architecture-review`。已有明确交付授权且需要实现时，使用 `eos-composition-delivery`。
