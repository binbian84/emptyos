# EmptyOS 通感与 App 协作

通感是把一种材料里的**结构**翻译到另一种媒介。比如，把「期待的回归晚了一拍」翻译成「动作走到边界，再多等一拍才落位」。好点子应该能指出原材料的哪一处支持这个对应，转译到哪一步开始失效，以及人能用什么简单实验感受到差异。

需要将一个方向推进到只读验证或实际交付时，使用[跨 App 与跨媒介协作 SOP](EMPTYOS-COMPOSITION-SOP.md)。

## 基本能力

下表按组合时的作用归纳。16 个能力名取自内核定义，具体启用的 provider 由运行环境决定。来源见 [能力定义](../emptyos/capabilities/types.py)和[注册代码](../emptyos/capabilities/setup.py)。

| 作用 | 内核能力 | 可以交接的材料 |
| --- | --- | --- |
| 获取 | `read`、`search`、`browse`、`see`、`listen`、`footage` | 文本、匹配项、页面、图像、转写、素材候选。`see` 的入口是采集图像，`listen` 的入口是语音转写。歌曲的和弦与段落分析由 Song Study 实现。 |
| 解释与转换 | `think`、`translate`、`pronounce` | 解释、候选方案、译文和音素评分。定量测量由对应的分析器提供，推理结果可以引用测量。 |
| 表现 | `speak`、`draw`、`animate`、`model`、`artifact` | 说话音频、图像、视频片段、参数化 3D 模型、独立 HTML。交接时保留路径或产物 ID，说明它所表现的观察。 |
| 留存与交付 | `write`、`send` | 内部记录和对外交付。对外交付按既有确认流程执行。 |

## 协作怎样发生

| 场景 | 现有机制与源码核对结果 |
| --- | --- |
| 现在就需要另一个 App 的结果 | `call_app` 返回目标方法的结果，`try_call_app` 另带失败原因。Song Study 已用它把分析讲义保存为 KB case，再按需向 Learn 添加阅读和测验，已有用户修改受覆盖检查保护。[App 调用](../emptyos/sdk/base_app.py#L1460) · [Song Study 交接](../apps/extension/media/song-study/app.py#L402) |
| 某件事完成后要留下旁路记录 | 用事件通知订阅者。Folio 写答案之后发 `folio:answer_saved`，Reactor 订阅并记日志。源内容和后续所需的参数仍由 owning App 提供。[Folio](../apps/public/labs/folio/app.py#L431) · [Reactor](../apps/public/standard/reactor/reactions_learning.py#L221) |
| 需要复跑、预览，并让人选择要执行的方案 | Replay 按注册表查动作，可将推理 JSON 或动作的结构化结果交给下一步。需要审核时从 Rooms 恢复结果。Workflows 的通用图执行器只自动执行策略允许的可逆 verb，业务拒绝默认停止，也可显式配置分支。模板链通过 `prev_output` 移交。[Replay 执行器](../apps/public/standard/replay/replay.py#L118) · [Workflows 路由](../apps/public/labs/workflows/defs.py#L260) · [模板链](../apps/public/labs/workflows/templates.py#L170) |
| 需要在一份材料上保持出处和范围 | Folio 已能解析用户指定的 SourceSet，显示参与推理的段落并检查引用编号。客户材料走本地模型，保存的衍生答案也继承来源标签。做新的媒介转换时需要重用来源约束和保密边界。[Folio 实现](../apps/public/labs/folio/app.py#L290) · [SourceSet](../emptyos/sdk/source_set.py) |

协作的基本单位是下一步能用的东西。每次交接都要说明**从哪里来、要保住什么、可以变什么、怎么知道成功**。例如，给 Viz 的内容是「第 4 拍换回 C 还是保留 G，其他三拍相同」，再附上来源锚点和对照要求。拓扑可以定位已有入口与依赖，跑通与否需要看具体参数、返回值和产物。[拓扑构建](../emptyos/web/topology.py#L143)

## 四种值得试的组合

前两列中的组件都已读源码。第一条已写成 Replay 草稿，并核对了本机预览和离线交接。其余三条保留为组合方向。

| 组合 | 可用接点 | 让想象力发挥作用的地方 | 验收 |
| --- | --- | --- | --- |
| 听见结构 → 看见变化 | Song Study 的 `lesson_facts` 或手写观察 → Replay 构思 → Rooms 审核 → Viz 动画。[声音摘要](../apps/extension/media/song-study/analysis.py#L506) · [Viz](../apps/public/standard/viz/generation.py#L631) | 把回返、停顿或偏移对应为动作结果，先比较空间路径、运动约束与明暗三种机制。 | 同一时间轴对比只改变一个结构变量的 A、B 两段。观众能指出变量和转折。 |
| 工程原理 → 预测实验 | 从 Folio 选两条原文，手动提交可使用的摘录，由 Viz 生成 `chart` 或 `anim-explainer`。[Folio](../apps/public/labs/folio/app.py#L363) · [Viz 预设](../apps/public/standard/viz/shared.py#L560) | 把一个「哪里会变」的问题做成先预测、后揭晓的对照。例如先给电缆热模型的输入与两个边界条件，再让人预判温升方向。 | 参数、单位和适用条件都能回查。定量曲线由已有工程计算结果提供，便于对照。 |
| 对话中的一次转折 → 两种场面 | Video Digest 的时间戳转写 → 手动提取片段 → Improvisation Center 构思 → 人选一条发展成分镜。[转写](../apps/public/standard/video-digest/queue.py#L174) · [即兴生成](../emptyos/sdk/creative_improv.py#L40) | 保留同一台词、目标和结局，分别用人物距离与动作打断表现权力变化。 | 两种场面给人不同的理解线索，观察者能指回原话的时间点。 |
| 和弦回环 → 创作练习 | Song Study 的已听辨要点 → KB case → Learn 阅读和测验，App 已有这段交接。新增内容先由人把两组和弦录成短小练习。[课程交接](../apps/extension/media/song-study/app.py#L465) | 保留旋律和节拍，只改主和弦回归的位置。把第三个变体交给学习者自己设计。 | 学习者能在陌生进行里识别同一种手法，再做出自己的变体。 |

## 首个样例

[听见结构，看见变化](../examples/replays/hear-the-structure-see-the-change.md)可以由 Replay 读取。默认用自造材料。A 是 `C–F–G–C`，第 4 拍回到 C。B 是 `C–F–G–G`，下一轮首拍才回到 C。两段音序已明示，画面只需要把回归位置做清楚。

样例已验证预览和审核交接。Viz 动画生成和观众试验仍待验收。

| 表现方式 | 可以看见什么 | 类比的边界 |
| --- | --- | --- |
| 空间路径 | 标记在 C、F、G 三个位置移动。A 在第 4 拍落回起点 C，B 在 G 多停一拍。 | 路径的距离与真实音程无关。 |
| 运动约束 | 标记来到归位槽。A 在第 4 拍扣合，B 在槽口多保持一拍。 | 机械扣合表达这段练习里的时点。音乐里的解决程度还受音色、声部和语境影响。 |
| 明暗变化 | 起点在回归时亮起。两段采用相同色调和亮度，亮起相差一拍。 | 光的亮度在这里只指示时点。 |

样例先试空间路径。让观众在揭晓前指出返回的拍点，再问他能不能用同一机制画出「提前一拍」的变体。普通口头解释与通感动画各做一版，比较辨认变化的用时，以及观众能否把理解迁移到新素材。把未通过的样例也留作素材。现有即兴方法已要求多条候选、写出因果、由创作者挑选，可以沿用这套比较方式。[即兴创作方法](CREATIVE-IMPROVISATION-METHOD.md)

回放输入保留人选的简短公开观察与出处。Replay 现有 `think` 步骤使用当前模型路线，Folio 的来源授权不会随复制的文本自动传到 Replay 或 Viz。输出是否成功要检查 Viz 记录是否出现和动画是否符合验收，Rooms 的动作状态只能说明执行情况。[Replay 步骤](../apps/public/standard/replay/replay.py#L118) · [Rooms 执行](../apps/public/standard/rooms/pending.py#L1018)
