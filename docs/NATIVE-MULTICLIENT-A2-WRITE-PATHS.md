# 随手记与任务的写入口清单（三端计划 A2）

> 计划行：`_plans/native-multiclient.md` A2。规范：`docs/NATIVE-MULTICLIENT-PLAN.md`。
> 盘点日期 2026-11-15，代码基于 `7f605def0`。每一行都打开源码核实过（盘点时，或两名对抗审查者核查时；审查补上的 Telegram 和 CLI 探测两条由盘点者再次打开确认），`文件:行` 指向写入或调用的那一行。
> grep 只用来找线索；凡是没打开源码的，都放在 §6「未核实」里，不计入清单。

本文件回答 S2a 需要的三个问题：随手记和任务的数据**写在哪里**、写入时**怎么认出是哪个对象**、**哪些写入经过受控入口**（哪些不经过）。这里只记录现状，不提出协议设计。

## 1. 数据放在哪里

| 数据 | 位置 | 依据 |
|---|---|---|
| 随手记 | vault 中单个文件 `00_Inbox/_captures.md`（vault-map `[quick-action] inbox`）；没有 vault-map 时退回 `data/captures.md` | `apps/public/core/quick-action/app.py:84-88`；vault-map 第 171 行 |
| 随手记归档 | 同一个文件里的 `## Archive (<时间>)` 段。**归档不是一种独立状态**：`parse_captures` 不看段落（`emptyos/sdk/utils.py:293-312`），所以归档行仍会出现在 `list_captures`、`/api/pending` 和首页计数里；新随手记追加在文件末尾，也就是最后一个归档段的下面（`app.py:152-156`、`:410`）；`/api/clear` 只跳过以 `# Archive` 开头的行（`:677`），它自己写的 `## Archive (...)` 标题会被当作普通行保留，下一次清理时，之前归档段里的随手记会被重新排一遍。按位置分不出哪些已归档 | `quick-action/app.py:653-694` |
| 任务（默认落点） | inbox 项目笔记 `10_Projects/inbox/inbox.md`，不存在时自动创建 | `task/app.py:287-291` → `projects/app.py:603-655`、`:693-720` |
| 任务（其他） | 任何项目笔记；`eos task add --file` 指定的任意文件；任务索引扫到的任意笔记 | `task/app.py:293-305`；索引见下一行 |
| 任务索引范围 | 本地扫描 vault-map `[task] scan_folders`（本机为 `10_Projects,20_Areas,50_Journal`，代码默认值是 `00_Inbox,20_Areas`），跳过 `templates`、`skills`、`_archive` 等目录；再并入 projects 的 `get_all_tasks` 和 journal 近 90 天的 `get_tasks` | `task/indexer.py:129-146`、`:153-183`、`:217-237` |
| 任务归档 | `40_Archive/task-archive/<年>.md`（索引不扫描这里） | `task/archive.py:33-122` |
| 机器侧状态 | `data/apps/task/recent_adds.json`（语音去重用；最多 20 条只在第一次语音撤销之前成立，撤销会把 `deque(maxlen=20)` 换成普通列表，`voice.py:88-89`，之后到重启前不再有上限）；`data/idempotency/<app>.json`（手机重发去重用，保留 14 天、最多 2000 条） | `task/app.py:85-102`；`emptyos/sdk/idempotency.py:1-45` |

**和 CLAUDE.md 不一致的地方：** CLAUDE.md 写的是任务 app「扫描整个 vault」，实际只扫上表列出的三个目录，再加两个委托来源。`00_Inbox` 在本机不在扫描范围内。

## 2. 对象现在怎么被认出

| 对象 | 写入时用什么认它 | 后果 |
|---|---|---|
| 随手记 | **没有 ID**。删除/修改按「时间戳子串 + 正文前 40 个字符子串」匹配第一行（`quick-action/app.py:361-381`、`:397-411`）。时间戳精确到分钟 | 修改会生成新时间戳并把行移到文件末尾（`:393-410`），所以**改一次身份就变了**；同一分钟内开头相同的两条无法区分 |
| 任务（网页、手机按行操作） | `文件 + 行号`，task app 从 1 开始，projects 从 0 开始。17 个按行操作的路由里，只有 2 个**必须**带 `text` 做陈旧检查（`complete`、`complete-with-note`），5 个**可选**（`toggle`、`set-field` 的 done 字段、`archive`、projects `tasks/toggle`、`cascade/apply`），其余 10 个**根本不收** `text` | 文件里在它上面插入或删除一行，行号就指向别的任务。带了 `text` 的会拒绝，没带的照样写 |
| 任务（agent、语音、助手动词） | 正文**子串模糊匹配**，取第一个命中（`task/app.py:364-463`） | 两个任务正文有重叠时，可能改错任务 |
| 任务（语音撤销） | 原样的整行文字（`projects/app.py:657-674`） | 任务被勾选或改过就拒绝撤销，这是安全的方向 |
| 任务（boards） | `"{file}:{line}"` 字符串（`task/app.py:990-1014`），本质还是行号 | 同第二行 |
| 任务（项目结构升级） | `POST /projects/api/projects/{id}/upgrade` 把 `10_Projects/<id>.md` 移到 `<id>/<id>.md`（`operations.py:556-575`） | 这个项目里所有任务 `file:line` 身份的 `file` 那一半都变了 |

**没有任何一处给任务或随手记分配稳定 ID。** 所以 S1（定任务身份格式）是真正的前置条件，不是形式上的依赖。

## 3. 写入口清单

列说明——**锁**：`note` = 内核级笔记锁（`BaseApp.note_lock` → `VaultIndex.note_lock`，所有 app 共用同一把）；`app` = `BaseApp.write_lock`，只在一个 app 实例内互斥（`emptyos/sdk/base_app.py:2537-2586`）；`无` = 读改写过程不加锁。**陈旧检查**：写之前有没有确认对象还是调用方看到的那个样子。

### 3.1 随手记（quick-action 及直接调用它的入口）

| 入口 | 源码 | 动作 | 锁 | 陈旧检查 / 去重 |
|---|---|---|---|---|
| `POST /quick-action/api/add`（手机离线队列的目标） | `app.py:280-288` → `add` `:90-185` | 追加一行；`#dev`/`#bug`/`#dogfood` 转去项目，`#task` 转去任务，`#reminder` 转去提醒（默认关闭）；`#dharma`/`#study` 留在收件箱，分拣时再转（§4.7，已修） | note | 声明了 `idempotent=True`：带 `Idempotency-Key` 的重发会拿回第一次的回答 |
| `POST /api/capture`、`/api/save` | `:290-296` | 同上（别名，内部调 `api_add`） | note | **没有**幂等保护：账本按路由挂载（`emptyos/web/server.py:1979`），内部调用 `api_add` 绕过了它，带 key 重发会写两次 |
| `POST /api/smart-add` | `:274-277` → `:250-272` | AI 打标签后调 `add` | note | 没有幂等声明 |
| `POST /api/update` | `:383-415` | 删掉旧行，追加新行（时间戳换新） | note | 只匹配时间戳和正文前 40 字；找不到旧行**照样追加**新行 |
| `POST /api/dismiss` | `:417-421` → `:361-381` | 删一行 | note | 同上；找不到就什么都不做 |
| `POST /api/to-task`、`/api/to-done-task`、`/api/to-journal` | `:532-612` | 先在目标处创建，再删掉随手记行 | 目标 app 自己的锁 + note | 两步之间崩溃会留下两份（不会丢）；删除那一步用的匹配规则同上 |
| `POST /api/dedupe` | `:620-651` | 按正文去重，保留最早一条 | note | 不适用 |
| `POST /api/clear` | `:653-694` | 除最近 N 条外都移到归档段 | note | 不适用 |
| `POST /api/plan` → `/api/execute`（页面上的 Plan & Run） | `:435-496` | 交给 `voice-assistant.execute_plan` 执行一组动作，其中可能有 `capture.add`、`task.add` | 目标 app 的锁 | 执行器没打开，见 §6 |
| `eos capture` / `eos quick-action` | `:195-203` | 调 `add` | note | 走 CLI 路径，见 §4.4 |
| 语音 `capture.add`、助手 `/inbox`、agent、Telegram（动词注册表 `capture.add`，`stable` 级） | manifest `[[provides.verbs]]` → `add` / `voice_capture` `:187-193` | 调 `add` | note | 无 |
| 首页输入框 | `apps/public/core/hub/app.py:832-844` | `call_app("quick-action", "add" / "smart_add")` | note | 无 |
| dogfood 摩擦记录 | `apps/extension/dev/dogfood-agent/friction.py:62`、`:125-151` | **不写 `_captures.md`**：调 quick-action 的 `api_to_task`（`#dogfood` → `emptyos-dogfood` 项目，随后 `_remove_capture("")` 什么也不做，`app.py:363-364`）；另一条路径直接 `call_app("task", "add", project="emptyos-dogfood")`（`:147-151`） | 目标 app 的锁 | 跨运行去重：`seen_friction.json`，只有新摩擦才建任务（`:72-99`、`:125`） |

### 3.2 任务——task app（`apps/public/core/task/`）

非项目文件用 `app` 锁 `task:<路径>`；`10_Projects/` 下的文件借用 projects app 自己的锁 `projects:<id>`（`app.py:119-143`），所以 task 和 projects 写同一个项目笔记时**通常**是互斥的。有三个例外：

- task 从路径取 id（目录名或文件名），projects 用调用方传进来的 id，而找文件时不分大小写（`reading.py:331-352`）。`add_task_to_project("Inbox")` 拿的是 `projects:Inbox`，task 拿的是 `projects:inbox`：同一个文件，两把锁。
- projects 的 `_set_frontmatter_field` 用 `projects:{文件名}`（`app.py:437`）。项目笔记叫 `README.md` 或 `index.md` 时，锁名就是 `projects:README`。
- 借锁的判断写死了 `10_projects` / `projects` 目录名（`app.py:133`），不读 vault-map 的 `projects_dir`。

| 入口 | 源码 | 动作 | 锁 | 陈旧检查 / 去重 |
|---|---|---|---|---|
| `POST /task/api/add`（手机离线队列的目标） | `app.py:576-608` → `add` `:278-311` | 转给 projects 写进 inbox 或请求里的 `project`。路由不读 `file`，直接追加到任意文件的分支（`:293-311`）只能从 CLI `--file` 或 `call_app`/RPC 进去 | projects app 锁（直写分支用 task app 锁） | `idempotent=True` |
| `eos task add|done` | `:465-505` | `add` / 模糊匹配后完成 | 同上 | 模糊匹配 |
| 动词 `task.add`（语音/助手/MCP/agent，`stable`） | voice `voice.py:41-72` → `_add_to_project` `app.py:313-351` | 写进 inbox | projects app 锁 | 语音专用：同一句话短时间内重复会跳过（`voice.py:101-118`） |
| 语音撤销 `voice_undo_add` | `voice.py:75-92` → `projects.remove_task_line` | 删除那一整行 | projects app 锁 | 整行完全一致才删 |
| 动词 `task.complete` / `reopen` / `snooze` / `note`（`gated`） | `app.py:364-463` | 模糊匹配，改第一个命中的任务 | 按文件 | 无。`complete`/`reopen`/`snooze`（`_fuzzy_mutate`）在锁内重新找行，**找不到时仍把文件原样重写一次，还照样发 `task:completed` 等事件、向调用方报成功**（`:428-463`）；`note` 找不到会直接返回 `None`（`:399-401`）。查询为空字符串时匹配第一个任务（`:417`） |
| `POST /api/complete`（手机「标记完成」，不进队列） | `:769-817` | 只做「完成」，重复调用安全 | 按文件 | 必须带 `text`；正文变了就拒绝；文件必须在 vault 内 |
| `POST /api/toggle`（网页、朗读面板） | `:952-988` | 勾上 ↔ 取消 | 按文件 | `text` 可选——**不带就不检查**（朗读面板 `:922-927` 就不带） |
| `POST /api/complete-with-note` | `:819-873` | 完成并在下方插入备注 | 按文件 | 必须带 `text` |
| `POST /api/snooze` | `:744-767` | 把截止日往后推 | 按文件 | **无** |
| `POST /api/reschedule`（`days` 分支） | `:1152-1184` | 推迟 | 按文件 | **无** |
| `POST /api/set-field`、`/api/set-due`、`reschedule`（`due` 分支）、boards 的 `set_field` | `:1016-1150` | 改 done / due / actionability / priority / text | 按文件 | 只有 `field == "done"` 时才看 `text`。actionability、priority、text 至少确认那一行是勾选框（`:1074-1099`）；**due 什么都不确认，任何一行都会被加上 📅 日期**（`:1071-1072`） |
| `POST /api/snooze-batch` | `:626-683` | 批量推迟 | 按文件 | 只确认那一行仍是未完成的勾选框 |
| `POST /api/triage/promote-batch` | `triage.py:218-239` → `set_field` | 批量标 `#next` | 按文件 | 只确认那一行是勾选框（经 `set_field`） |
| `POST /api/archive`、`/api/archive-batch`、`/api/triage/dedup` | `archive.py:36-143`、`triage.py:131-143` | 先追加到归档文件，再从原文件删除 | 归档文件用 `app` 锁；原文件按文件锁 | 带 `text` 时检查；删除前在锁内再确认一次 |
| `POST /api/attach-room` | `app.py:713-742` | 在任务行尾加或换 🗨️ 房间标记 | **无** | **无** |
| 重复任务再生成（完成时，默认关闭） | `:68-77` 及各完成路径 | 在下面插入下一次的任务 | 跟随完成路径 | — |
| 定时 `task-reminders-push`（08:05） | `:245-276` | **只读**，发通知 | — | — |

### 3.3 任务——projects app（`apps/public/standard/projects/`）

改已有项目笔记的写入用 `app` 锁 `projects:<id>`（例外见 §3.2 开头）。新建项目（`api_create`、`api_from_template`）、升级结构（`api_upgrade_structure`，`operations.py:353-396`、`:497-575`）和 `docs/create`（`extended.py:361-393`）不加锁。

**有 13 处写 vault 笔记时不经过 `write` 能力，直接调 `Path.write_text`**：app.py 2 处、dev_features.py 4 处、extended.py 1 处、operations.py 6 处，其中 4 处是新建或升级项目（`app.py:719` 加 operations.py 的 3 处）。operations.py 还有第 7 处（`:181`），写的是 `data/` 下的计算结果 JSON，不是笔记。标在「写法」一列。

| 入口 | 源码 | 动作 | 写法 | 陈旧检查 |
|---|---|---|---|---|
| `add_task_to_project`（call_app）、`POST /api/projects/{id}/tasks/add` | `app.py:603-655`、`:722-727` | 插入一行；项目不存在就新建 | `self.write`；新建项目时 `write_text`（`:719`） | 不适用 |
| `remove_task_line` | `:657-674` | 删掉完全一致的那一行 | `self.write` | 整行一致 |
| `POST /api/projects/{id}/tasks/toggle` | `:563-601` | 勾上 ↔ 取消（行号从 0 开始） | `self.write` | `text` 可选 |
| `POST /api/projects/{id}/tasks/bulk` | `operations.py:210-253` | 批量完成或**删除** | `write_text` | **无**；删除没有撤销，也不发事件 |
| `POST /api/projects/{id}/tasks/{line}/meta` | `operations.py:292-325` | 在任务下方插入元数据行 | `write_text` | 只确认那一行是勾选框 |
| `POST /api/projects/{id}/tasks/{line}/assign` | `app.py:275-321` | 派给 staff，写回 `assigned:` 行 | `write_text`；**持锁期间还在等 staff 返回** | 只确认是勾选框 |
| 项目工具计算附件 | `operations.py:183-191` | 插入 `calc:` 行 | `write_text` | 只确认行号在范围内 |
| `POST /api/projects/{id}/cascade/apply` | `scheduling.py:234-277` | 批量改截止日 | `self.write` | `text` 可选 |
| 迭代 / 里程碑 / 发布、元数据、状态与阶段等 | `dev_features.py:192-354`、`extended.py:564-602`、`app.py:380-443`、`:829-908` | 改项目笔记的其他部分（不改任务行，但整份重写的是**同一个文件**） | 混用两种 | — |

### 3.4 通过 `task.add` / `add_task_to_project` 写任务的其他 app

每一条都只调用上面的入口，不自己写文件。

| 调用方 | 源码 | 目标 |
|---|---|---|
| 日历快速添加 `POST /calendar/api/quick-add` | `apps/public/standard/calendar/app.py:418-439` | `task.add` |
| markitup 评审意见转任务 | `apps/public/standard/markitup/app.py:630-663` | `task.add`（每条记 `task_sent`，所以重复点击不会建两次） |
| canvas 提升为项目 | `apps/public/labs/canvas/app.py:669`、`:716-717` | `add_task_to_project` |
| feedback 转路线图 | `apps/public/labs/feedback/app.py:337`、`:355-356` | `add_task_to_project` |
| GitHub issue 导入 | `apps/public/standard/github-connector/app.py:131-151` | `add_task_to_project` |
| rooms 把任务挂到房间 | `apps/public/standard/rooms/rooms_core.py:1505-1524` | `add_task_to_project` |
| quick-action 标签转发、转任务 | §3.1 | 两者都有 |
| braindump（经 rooms 审核门，Apply 时才写） | `apps/public/standard/braindump/pipeline.py:185` → `emptyos/sdk/capture_routes.py:147-172` → 执行 `rooms/pending.py:978-980` | `task.add` |
| opportunity-radar（提议） | `apps/personal/opportunity-radar/app.py:245` | `task.add` |
| staff 定时班次 | `apps/personal/staff/shifts.py:384`（`_exec_step`）、`:427` | `call_app(app_id, method, **args)`，method 由 LLM 选；允许列表只按 app（含 `task`），所以 task 的任何公开方法都能在定时任务里被调用 |
| **Telegram 双向桥（本机已开启）** | `plugins/telegram/plugin.py:491-518`（允许列表取自全部语音动词，含 `task.add`、`capture.add`）、`:847`（每条消息当一次 rooms 对话） | `[DO:]` 走审核门；`stable` 动词在本机的 autopilot 设置下会自动执行（tg-life-surface 计划 T11 的结论：实测只有 `task.voice_add_task` 自动执行）。消息进度在一整批（最多 10 条）处理完后才保存（`:763-786`），中途被 restart.bat 杀掉，已处理的消息会再来一遍，`task.add` 就再写一次；这条路径没有幂等 key |
| 从模板建项目 `POST /projects/api/from-template` | `apps/public/standard/projects/operations.py:495-545` | 用 `write_text` 写入模板里的初始 `- [ ]` 行 |

### 3.5 通用入口：能调用任意 app 方法

它们最终都会调到上面某个方法，但**调用方可以绕过路由层的参数检查**。

| 入口 | 源码 | 说明 |
|---|---|---|
| `POST /api/apps/{app}/rpc/{method}` | `emptyos/web/server.py:558-590` | 任意公开方法、任意参数；拒绝下划线开头的方法 |
| agent 的 `call_app` 工具 | `emptyos/sdk/agent_tools/call_app.py:82-130` | 任意 app 的任意公开方法 |
| agent 的 Write / Edit 工具 | `emptyos/sdk/agent_tools/write.py:86`、`edit.py:440`、`:533` | 在 daemon 进程里用 `write_bytes` 写任意绝对路径，不加锁 |
| `POST /agent/api/mcp/tools/call` | `apps/public/standard/agent/routes.py:287-317` | 在 daemon 里运行 CallApp、Write、Edit、Bash；文档字符串写明「No consent gate here」，只拒绝浏览器式请求，所以本机任何进程都能调用，绕过 CallApp 的 `permission="ask"` |
| 入站 MCP 服务 | `emptyos/mcp_server.py:42` | 暴露 Bash、Write、Edit、CallApp 等工具，**不是**动词注册表。按注册表和资格级别把关的是出站 foundry（`emptyos/mcp_outbound_server.py`），本机未开启 |
| 语音规划执行 `voice-assistant.execute_plan` | `apps/public/standard/voice-assistant/planning.py:63-130`；HTTP `/api/execute-plan`、`/api/dispatch`（`:145-178`）；quick-action 转发（`app.py:492`） | 每一步重新对照语音意图注册表、校验参数，然后调一次 `call_app`，不重试。`task.complete` 等 `gated` 动词只声明了 `assistant` 界面（task manifest），语音规划调不到 |
| rooms `[DO:]` 执行 | `apps/public/standard/rooms/pending.py:885-990` | 先认领、`_arg_gate_error` 校验，然后调一次 `call_app` |
| `POST /api/delegated-action` | `emptyos/web/routes_auth.py:762-835` | 执行任意 `app.method`；本机未开启 |

### 3.6 Android（`clients/android/app/src/main/java/net/emptyos/mobile/`）

| 动作 | 源码 | 到 PC 的哪里 | 身份 / 去重 |
|---|---|---|---|
| 新建随手记 / 任务（表单 `offline = "queue"`） | `FormScreen.kt:165` 先进 Outbox → `OutboxSync.kt:47` `postWithKey` | `/quick-action/api/add`、`/task/api/add` | Outbox 每条有自己的 `Idempotency-Key`（`EmptyOsApi.java:134-136`、`:169`），重发用同一个 key |
| 标记完成（行操作，不进队列，必须在线） | `FormScreen.kt:239` → `:210-215` `api.post` | `/task/api/complete` | 发 `file`、`line`、`text`（来自 task manifest 的 `send`） |
| 改笔记正文（任何笔记，包括 `_captures.md` 和项目笔记） | `NoteEditorActivity.kt:212-259` | `/notebook/api/save` | `base_sha256` 指纹；不一致返回 409 和当前内容 |

PC 端的去重（`emptyos/web/server.py:2198-2240` → `emptyos/sdk/idempotency.py:170-207`）：同一 key 并发进来会排队；第一次**成功写完并把回答记进账本之后**，重发才会拿回旧回答。

### 3.7 改整篇笔记的入口（`_captures.md` 和项目笔记都是笔记）

| 入口 | 源码 | 锁 | 陈旧检查 |
|---|---|---|---|
| 网页共享笔记编辑器 `POST /api/vault/write` | `emptyos/web/routes_vault.py:329` 起；锁 `:133-175` | note | `base_sha256`（S4） |
| 手机笔记保存 `POST /notebook/api/save` | `apps/public/standard/notebook/app.py:355-375` | note | `base_sha256` 必填 |
| `POST /api/vault/write-bytes`（`overwrite: true`） | `emptyos/web/routes_vault.py:445-575` | note，但锁名取自未经 `resolve()` 的路径，大小写和文件不同时拿到的是另一把锁（`/api/vault/write` 在 `:376-400` 防了这一点，这里没有） | **无** |
| 项目文档 `POST /projects/api/projects/{id}/doc` | `apps/public/standard/projects/workspace.py:308-334`；`_project_doc_path` `:85-111` 接受主笔记 `{id}/{id}.md`（包括 `10_Projects/inbox/inbox.md`） → `vault_set_body`（`emptyos/sdk/base_app_vault.py:670-705`） | note（和 projects 自己的 `app` 锁不互斥） | **无**，整个正文直接替换 |
| rooms `[DO:rooms.write_note]`、replay 的提炼提议 | `apps/public/standard/rooms/pending.py:125-163`、`:921-937`；`emptyos/sdk/sandbox.py:180-205` | **无**；Apply 时直接 `Path.write_text` | 有内容相等检查，但它是同步的，挡不住一个已经读完、还没写的 `note` 锁持有者 |

### 3.8 不经过 daemon 的写入

| 来源 | 说明 |
|---|---|
| 电脑上的笔记编辑器（Obsidian）、Obsidian Sync 从其他设备同步过来的修改、手工编辑 | 直接改文件。daemon 只能事后通过 `vault:changed` 知道（`task/app.py:145-150` 只是让索引失效） |
| 其他进程或会话直接写 vault 文件（脚本、Claude/Codex 会话、备份恢复） | 同上，不受任何应用锁约束 |
| 自己起本地内核的 CLI（daemon 可能正在运行） | 见 §4.4 |

## 4. 并发与旁路——S2a 要处理的现状

### 4.1 有两种锁，彼此不互斥

`note` 锁对所有 app 共用；`app` 锁只在单个 app 实例里有效。task 和 projects 两个 app **一处都不用 `note` 锁**，只用 `app` 锁；网页编辑器和手机笔记保存用的是 `note` 锁；journal 写日记用自己的 `app` 锁 `daily:<日期>`（`apps/public/standard/journal/app.py:182-189`）。

由此有两种互不排斥的组合：

- **项目笔记**：用笔记编辑器保存 `10_Projects/inbox/inbox.md`，和同时发生的 `add_task_to_project` 之间没有互斥。S4 的指纹检查在 `note` 锁内比对，但 projects 那一侧的写入不拿这把锁，所以比对和写入之间仍有空档。
- **日记里的任务**：任务索引会读近 90 天日记里的勾选框（`task/indexer.py:228-233`），在网页上勾选它们走 task 的 `task:<路径>` 锁。reactor 往同一篇日记追加记录走 journal 的 `daily:` 锁，手机保存那篇日记走 `note` 锁。三者两两不互斥，CLAUDE.md 说的「读改写竞争」在这里会丢掉其中一方的修改。

`_captures.md` 不受影响：quick-action 的写入全部用 `note` 锁。

### 4.2 不经过 `write` 能力的写入

projects 有 13 处用 `Path.write_text` 直接写（§3.3）。和走 `self.write` 的写入相比，它们**只少了一样**：不经过能力层的 vault 路径限制。另外两点两者一样：

- 都不是原子替换。`write` 能力不传 `atomic=True` 时也是直接 `write_text`（`emptyos/capabilities/providers/filesystem.py:43-51`），而 task、quick-action、projects 三个 app 没有一处传 `atomic=True`。
- `VaultIndex` 的「race candidate」告警都看不到。这个告警只在 VaultIndex 自己的 4 个写方法里调用（`vault_index.py:937`、`:959`、`:998`、`:1111`），`self.write` 不经过它们。

### 4.3 完全不加锁

`POST /task/api/attach-room`（`task/app.py:713-742`）读改写不加锁，也不检查陈旧。

### 4.4 CLI 会在 daemon 运行时自己起一个内核写入

有两种情况，两个进程的锁各管各的。这两条都是读代码推出来的，没有实测。

1. **探测失败就不找 daemon（更常见）。** CLI 先用 `probe_health` 访问 `/api/health`，超时 1–2 秒，任何异常都算「没有 daemon」，包括 401 和回应慢（`emptyos/cli/_common.py:155-161`、`:193-198`）。这时直接走 `_run_locally`（`emptyos/cli/main.py:180-203`），而 `:9000` 其实还活着。daemon 启动期间同样如此，因为 vault 扫描完成前 `:9000` 不监听。quick-action 和 task 都声明 `services = []`，所以不受 `daemon_required` 保护（`main.py:165`）。
2. **转发超时后重做一遍。** 转发给 daemon 时（`/api/cli`，`main.py:265`，超时 120 秒），遇到 `URLError` 或 `OSError` 就打印「Daemon unreachable」并在本进程里再执行一次（`:295-307`）。urllib 只把发请求那一步包装成 `URLError`；读响应超时抛出的是 `TimeoutError`，也是 `OSError` 的子类。所以 daemon 已经在执行、只是超过 120 秒没回时，同一条 `eos capture` / `eos task add` 会写两遍。

### 4.5 幂等账本不是提交记录

账本在业务写入**之后**才记下回答（`idempotency.py:200-204`）。写入完成、记账之前进程被杀掉，同一个 key 重发时会再写一次。另外账本只保留 14 天，而且每个 app 超过 2000 条时会先淘汰最旧的（`idempotency.py:116-118`），这个上限由该 app 所有幂等路由共用。所以不到 14 天的重发也可能被当成新请求。规范 S2b 已经写明「既有短期幂等缓存不能替代提交日志」，这里给出具体位置。

### 4.6 两步操作不是原子的

随手记转任务（§3.1）、归档（§3.2）都是「先写目标，再删源头」：中途失败会留下重复。但随手记删的是「同一分钟、正文前 40 字相同」的第一行（`quick-action/app.py:374-377`），所以同一分钟内两条开头相同的随手记，转第二条时删掉的是第一条，而第一条从没转过，就丢了。projects 的批量删除（`operations.py:210-253`）没有撤销，没有陈旧检查，也不发事件。

### 4.7 一个会丢数据的写入口

`quick-action.add` 的标签路由有四种：project、task、reminder 和 app（`#dharma`、`#study` → dharma-log，`app.py:509-517`）。前三种各有分支，**app 没有**（`:115-134`）。代码直接往下走：设置 `routed_to`，发 `capture:saved`，然后返回成功。`_captures.md` 和 dharma-log 都没写。`capture:saved` 的监听者只有 reactor 的缓存清理和动作日志（`reactions_life.py:15`、`reactions_system.py:35`），也不会补写。只有 `/api/to-task`（`:542-557`）处理了 app 类型。

所以 `POST /quick-action/api/add {"text": "read X #study"}` 会返回一个条目，但这条随手记哪里都不存在。手机离线队列、语音、首页输入框都走这个入口。

**2026-11-15 已修（A2 之后的单独提交）。** 添加随手记时不再执行 app 路由：`#dharma`/`#study` 带着标签留在收件箱，由分拣 `/api/to-task` 送去 dharma-log。没有在添加时直接调用接收方，原因是它会做一次 LLM 解析，而手机的读超时是 8 秒，超时就重发。另外，任何路由失败或缺分支时，随手记都会退回收件箱并记一条日志。由 `tests/test_unit_quick_action_tag_routes.py` 固定。

## 5. 接入清单——S2f 要把哪些入口纳入版本保护

S2f 的验收标准是「逐入口写入均产生权威版本，不留旁路」，下表就是它的逐项清单。

**没有一个入口是完全受控的。** 文件被同一把锁保护时，才算一个写入受控。可同一个文件的写入方用的锁不同（§4.1），所以即使有陈旧检查的入口，也可能被另一种锁下的写入覆盖。下面按「自身的检查」和「锁的问题」分开列。

| 类别 | 入口 | 现在缺什么 |
|---|---|---|
| **自身有陈旧检查** | quick-action `add` 系列（只新建，不改已有对象）；task `complete`、`complete-with-note`；projects `remove_task_line`；archive；网页和手机的整篇笔记保存（`base_sha256`） | 稳定身份、持久版本；和其他写入方共用一把锁 |
| **自身没有陈旧检查（或可选）** | quick-action `update`、`dismiss`、`to-*`；task `toggle`（不带 text 时）、`snooze`、`reschedule`、`set-field`（非 done 字段）、`snooze-batch`、`promote-batch`、模糊匹配动词；projects `tasks/toggle`、`tasks/bulk`、`meta`、`assign`、`cascade/apply`；`/api/vault/write-bytes`、项目 `doc`、rooms/replay 的笔记写入；§3.4 的所有调用方；§3.5 的通用入口 | 版本基准；行号或模糊匹配要换成对象 ID |
| **锁不对或没锁** | 项目笔记：projects 与 task 的 `app` 锁 ↔ 笔记保存、项目 `doc`、`write-bytes` 的 `note` 锁；日记里的任务：task、journal、笔记保存三种锁；projects id 大小写不同或笔记名为 README/index 时；无锁：task `attach-room`、projects 新建/升级/`docs/create`、rooms/replay Apply、agent Write/Edit；projects 的 `write_text`（绕过能力层）；daemon 运行时自起内核的 CLI（§4.4） | 统一的锁或单一提交入口 |
| **会重复写** | Telegram 桥在重启后重放一批消息；`/api/capture`、`/api/save` 带 key 重发；幂等账本写入后、记账前崩溃（§4.5）；CLI 转发超时后重做（§4.4） | 持久的操作回执（S2b） |
| **丢失：返回成功但没写，或删错** | 同一分钟、开头相同的随手记转换时删错（§4.6）。（`#dharma`/`#study` 丢失已修，§4.7） | 先修缺陷，再接入 |
| **外部：daemon 管不到** | Obsidian 编辑、Obsidian Sync、其他进程直接写文件 | 只能事后导入（S2g） |
| **外部：daemon 管不到** | Obsidian 编辑、Obsidian Sync、其他进程直接写文件 | 只能事后导入（S2g） |

## 6. 未核实（只有线索，不计入清单）

语音规划执行、rooms `[DO:]` 执行和 MCP 已在审查中打开源码核实，移到 §3.5。staff 班次移到 §3.4。

- **直接写勾选框行的其他 app**：grep 在 11 个文件里找到 `"- [ ] ..."` 字面量。打开看了 5 处（`apps/personal/briefing/digest.py:169`、`apps/personal/jobs/briefing.py:531`、`apps/personal/jobs/routes_research.py:216`、`apps/public/labs/operate/shared.py:395`、`apps/public/standard/replay/shared.py:191`）：都是在自己生成的笔记里写清单。只要那篇笔记在任务索引范围内，这些行就会成为任务，但写入方并不是「任务写入口」。projects 的 `from-template` 是真正写任务行的入口，已列入 §3.4。其余几处没有逐个打开。S2 切片要先定边界：同步域只覆盖哪些文件里的任务，不能把每个会写勾选框的 app 都当成任务写入口。
- **Job Scout、growth 等代理产出**：已有记忆（`project_task_actionability_organization`）说收件箱里约 97% 是机器产出。staff 班次的路径已核实（§3.4），但具体是哪几个代理、各自走班次、rooms 审核门还是 agent 工具，没有逐个确认。
- **静态导出包**：`quick-action/export.py:1-60` 已核实只写浏览器 IndexedDB，单向快照，不回放。`projects/export.py` 没有打开。
