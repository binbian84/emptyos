---
name: eos-composition-delivery
visibility: public
description: "Deliver an authorized EmptyOS cross-app or cross-media handoff. Use when implementing and verifying a source link, timed caption, versioned artifact, approval resume, or business receipt."
---

# EmptyOS 组合交付

读 [协作 SOP](../../../docs/EMPTYOS-COMPOSITION-SOP.md) 和[工程工作循环](../../../docs/ENGINEERING-WORK-LOOP.md)。继续长期项目时读 Vault 的 `10_Projects/emptyos-composition/`，按现有 `eos-session-resume` 认领明示的计划行或照本轮授权完成一个交付。组合台账中的其他方向保留为候选。

1. 用实际注册入口重走既有路径。写清要保持的证据、授权、旧数据行为和完成条件。确认生产端交出的真实字段，到消费端独立核对，按第一处语义偏差修复。
2. 复用已有调用、时间轴、原件定位、哈希检查、回执或审核机制。跨媒介转译只改用户允许变化的部分。先验证两处同形消费再考虑共享 SDK。
3. 按正常入口验收，与最相关的失败样本比较。定时资料核对原件和区间，实体校验版本，动作以真实账本或产物为准。涉及审核、重试、撤销、重进或并发时验证对应路径；回归要能在已知旧行为下失败。
4. 完成适用的仓库检查、审查和提交，记录真实环境和复现证据。已提交、已隔离验收、已在主服务生效依实际证据分别标明。按本轮授权更新对应组合或计划行，保留其余方向及独立验收边界。

纯探索、方案比较或用户要求只读时用 `eos-composition-discovery`。外部交付、真实数据修改和 daemon 操作遵循原有授权与规则。

## When not to use

纯探索、方案比较或用户要求只读时用 `eos-composition-discovery`。
