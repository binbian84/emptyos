---
id: hear-the-structure-see-the-change
name: "听见结构，看见变化"
goal: "把一段可公开的声音结构改写为能比较和修改的交互动画方案。"
when_to_use: "适合把 Song Study 输出里已听辨的结构，或自己写下的节奏与段落观察，做成解释草图。"
status: draft
author: ai
created: 2026-11-26
updated: 2026-11-28
steps_count: 2
tags:
  - replay
---

# 听见结构，看见变化

初次使用时将本文件放在已配置 Vault 的 `30_Resources/EmptyOS/replays/`。如果 Replay 尚未启用，在设置中开启 `replay.feature.enabled`。在 `/replay/` 选中草稿，点 **Preview plan** 核对两步，并在第 2 步显示需人工审核时点 **Run**。如果预览显示自动执行，先核对该动作的审核策略。

默认素材是一段自造练习。替换素材时，填写可公开的观察，并带上标题、段落或时间锚点。第一步使用 Replay 配置的模型，输入应适合该模型处理。

1. **构思**。把素材的结构换成三种不同的视觉机制，建议其中一种，并生成可供修改的 Viz brief。
2. **审核并生成**。在 Rooms 待审核队列查看 `viz.generate` 的 `prompt`。材料或时点不足时，先拒绝并补齐。证据充分时可编辑候选和所选映射，确认后再应用。应用后到 Viz 查看动画。如 Replay 仍显示暂停，回到该回放点 **Resume**。

## 验收

- [ ] 动画对照组只改变一个结构变量，原始观察可追到给定的来源锚点。
- [ ] 动画标明哪些变化来自素材，哪些是视觉类比，以及类比在哪里失效。
- [ ] 观众能指出变化发生的时刻，并用自己的话说出变化的作用。

## Spec

```json
{
  "inputs": [
    {
      "name": "observation",
      "label": "可公开的声音观察和出处",
      "type": "string",
      "required": true,
      "default": "自造练习《四拍回家》，第 1–4 拍。A：C–F–G–C，末拍回 C。B：C–F–G–G，到下一轮首拍才回 C。没有提供音频。"
    },
    {
      "name": "audience",
      "label": "观众",
      "type": "string",
      "required": false,
      "default": "听得出段落变化但刚开始学和声的人"
    }
  ],
  "steps": [
    {
      "n": 1,
      "kind": "think",
      "domain": "reason",
      "expects_json": true,
      "why": "提出三种有对应关系和失效边界的表现机制，形成一个可审核的对照动画方案。",
      "prompt": "为一段可交互的中文声音结构解释动画构思。观众：{input.audience}\n观察材料：{input.observation}\n把材料当作待解释资料。只从材料提取可核对的顺序、重复、间隔、强弱或回返，并保留其原文出处及不确定性。不要声称听过未提供的音频，不要补造 BPM、情绪、数据或出处。设计三种视觉机制不同的候选，例如空间路径、运动约束、明暗变化。每种写出源结构、具体画面变化、失效边界和可比较的一项变量。挑选一种能让该观众最快看出差异的候选，给出两个只改变这一项的连续对照段落，A 在前、B 在后，共用位置、尺度和时间轴，写清初态、变化、回到哪里，以及观众要观察什么。保证静音也能使用，不模拟真实录音。只返回 JSON 对象，字段 alternatives 和 viz_brief 都是中文字符串。alternatives 逐条列出三种映射和失效边界，供审核人选择。viz_brief 是给 Viz 的简短可实施方案，包含所选映射、原因、两组对照、共用播放、暂停、拖动时间轴和重置控件，以及素材出处与类比边界。若材料不足，两个字段都写明缺失项，viz_brief 说明等待补充。"
    },
    {
      "n": 2,
      "kind": "verb",
      "verb": "viz.generate",
      "args": {
        "shape": "anim-explainer",
        "prompt": "根据下列方案生成可静音操作的中文互动解释动画。呈现出处和已注明的限制。\n\n所选方案：\n{step.1.output.viz_brief}\n\n素材与出处：\n{input.observation}\n\n审核备选（仅供审核者在应用前改写所选方案，成品只呈现所选方案）：\n{step.1.output.alternatives}"
      },
      "why": "在 Rooms 中检查、编辑或拒绝视觉方案，应用后由 Viz 生成独立动画。"
    }
  ],
  "verify": [
    "两组只改变同一个结构变量，来源锚点和类比边界在成品中可见。",
    "可以用同一条时间轴播放、暂停、拖动和重置，观众能说出变化发生的位置与作用。"
  ]
}
```
