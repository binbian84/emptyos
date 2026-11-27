# 三端形状契约与能力兼容矩阵（三端计划 A1）

> 计划行：`_plans/native-multiclient.md` A1。规范：`docs/NATIVE-MULTICLIENT-PLAN.md` §3「一份声明，三个界面」、§5。
> 盘点日期 2026-11-16，代码基于 `8c15a9544` 之后的 main。结论都打开源码核实过（盘点时，或对抗审查核查时），`文件:行` 指向依据。
> 这里只记录现状、写明契约规则和缺口，不改代码，也不定改名。

## 1. 结论

- **沿用 `[provides.mobile]`**，它就是三端共用的那份形状声明。改名不是前置条件，候选名列在 §7，由 Bin 决定要不要改。
- 现在的契约是**形状协议 v2**：两种 kind（`native`、`list`），一个 list 可以带一个新建表单（`create`）和最多 4 个行操作（`actions`）。服务端逐项校验后才发布，Android 只画它认识的部分。
- **网页不读这份声明。** auto-UI 只服务没有 `pages/` 目录的 app（`emptyos/web/server.py:1997-1998`、`:2064-2069`），而且是**按路由名字猜**的，跟 `[provides.mobile]` 无关。公开仓库里走 auto-UI 的只有 `repo`、`skill`、`tour` 三个，它们都没有声明 `[provides.mobile]`；声明了的 6 个 app 都有自定义页面。所以「一份声明，三个界面」现在只在 Android 一端成立。K1 的收敛范围是这 6 个 app 的自定义页面，加上 app-builder 的集合脚手架：它生成的 app 既走 auto-UI、又带一个 `[provides.mobile]` 列表（§2.4）。
- 声明目前**表达不了**：编辑已有对象、删除、统计卡、独立操作、分页与排序、超出 6 种的字段类型、详情字段的显示名、对象身份。§5 把这些列为显式缺口。
- Android 有几处**悄悄丢能力或把错误说成离线**（G12–G16），违反「不能降级丢能力」。
- 顺带发现一个安全问题（不属于 A1 的范围，已单独报告）：auto-UI 页面会把 app 的**全部**路由画成卡片，不过滤 operator 路由（`server.py:2068`）；而 `repo` app 的 `/api/exec`、`/api/edit`、`/api/write`（`apps/extension/dev/repo/app.py:475-497`）没有标 `operator=True`，在 user 姿态的部署里也能调用。

## 2. 现有契约（协议 v2）

### 2.1 服务端怎么校验和发布

`emptyos/web/mobile_catalog.py`：

| 规则 | 位置 |
|---|---|
| 协议号 `SHAPE_PROTOCOL = 2`；`native`、`list` 是 v1，`create`、`actions` 是 v2 | `:69-74` |
| `native` 只能是客户端内置的三个入口之一，而且只能由指定的 app 声明：`reader`→reader、`notebook`→notebook、`papers`→library | `:23`、`:379-389` |
| `native` 可选 `online_only`（布尔） | `:385-388` |
| `list` 的 `path` 必须是这个 app 自己注册的 GET 路由，并且**不是** operator 路由 | `:394-405` |
| `list` 需要简单的 `[provides.web] prefix` | `:397-399` |
| `title_field` 必填；`subtitle_field`、`detail_fields` 可选；都必须是简单字段名 | `:407-417` |
| `create`：标签、本 app 的非 operator POST 路由、1–12 个字段；`offline = "queue"` 要求路由声明了 `idempotent=True` | `:461-510` |
| 字段类型只有 6 种：`text`、`long-text`、`number`、`date`、`checkbox`、`select`；`select` 需 1–40 个选项，其他类型不能带选项 | `:76-79`、`:490-507` |
| `actions`：1–4 个，各有标签、本 app 的非 operator POST 路由、`send`（要发的行字段名，不重复）、可选 `confirm`；**行操作永远不进离线队列** | `:513-542` |
| 声明从磁盘实时重读，改了不用重启；读不了时沿用上一份能用的，并说明原因 | `:84-130` |
| app 自己的 `[i18n.<语言>]` 译文：只译 app 自己的标签，`%s` 个数要一致，最多 2 个；一条不合格就整张表不发 | `:138-191` |
| 被拒绝的声明写进目录的 `errors` 和 syslog；非 operator 部署里原因只写「not available」 | `:302-314` |
| 启动失败的 app 不发布；`list` 需要先把 app 加载起来才能核对路由，加载失败会记住，不会每分钟重试 | `:244-301` |
| 只有**声明了**的 app 进目录；没声明的 app 在手机上完全不存在 | `:235` |
| 目录文档的键：`shape_protocol`、`apps`、`client`（发布的 Android 安装包）、`labels`（有 app 自带译文时）、`version`（内容哈希）、`errors`；带 `?have=<version>` 且没变时只回 `unchanged` | `:226-241`、`:329-347` |
| 安装包：`client` 键 + `GET /api/mobile/client/apk` | `:194-217`、`:349-359` |
| 请求头 `X-EmptyOS-Workspace` 与当前 vault 不符时拒绝（409），防止手机把数据写进另一个 vault | `:41-59` |
| **第二个发布者**：旧的 `GET /api/apps` 也在每个 app 行里放 `"mobile": mobile_entry(...)`（按启动时解析的声明）。PC 太旧、没有 `/api/mobile/catalog` 时，Android 退回读它 | `emptyos/web/server.py:374`；`clients/android/app/src/main/java/net/emptyos/mobile/MobileCache.java:121-131`（目录 404 时退回）、`:178-190`（读 `/api/apps`） |

### 2.2 Android 怎么画

`clients/android/app/src/main/java/net/emptyos/mobile/`：

| 行为 | 位置 |
|---|---|
| 客户端协议 `SUPPORTED_PROTOCOL = 2`；认识的 native 入口同服务端三个 | `ShapeRegistry.kt:20-31` |
| 目录同步：前台每 60 秒一次，带 `?have=`；只有登录或工作区错误会结束会话 | `CatalogSync.kt` |
| 画不了的**条目**（协议太新或 kind 不认识）在首页显示一张卡片，并在 PC 有新安装包时提供更新 | `MainActivity.java:697`、`:722-728`、`:661-664` |
| 画不了的**部件**（表单有不认识的字段类型、或部件协议太新）**直接不画**，没有提示：「＋」按钮和行操作消失，首页卡片退回「Read-only」 | `FormSpec.kt:127-133`；`MobileListActivity.java:70`、`:186`；`MainActivity.java:673-674`、`:707-708` |
| `online_only` 的条目离线时不显示（这是 `docs/APP-DEVELOPMENT.md` 写明的行为） | `MainActivity.java:698` |
| 有 `create` 的 app，在手机连过某个工作区之后，首页上多一个「＋ 新建」按钮 | `MainActivity.java:668-680` |
| 底栏的「书」「笔记」两个入口，按目录里有没有对应 native 条目决定；还没有目录时都显示 | `BottomBar.kt:26-40` |
| 还没有目录时，首页用写死的书、笔记、论文三张卡片 | `MainActivity.java:711-715` |
| 列表：路由必须返回**裸数组**。连上了但返回的不是数组（比如 `{"error": ...}`）时，抛出的异常被同一个 `catch` 接住，**显示成「离线 · 缓存列表」或「连接 PC 以加载」**，用户看不出是 PC 出了错 | `MobileListActivity.java:136-148` |
| 列表整份拉取并缓存，客户端不分页；服务端自己可能截断（见 §4 quick-action） | `:136-142` |
| 列表行显示标题 + 副标题；搜索只在标题和副标题里找 | `:98-102`、`:163-171` |
| 详情：逐个显示 `detail_fields`，**标签就是字段名本身**（下划线换成空格），不经过任何译文 | `:174-182` |
| 列表状态行一律写「· read-only」，即使有新建表单和行操作 | `:159` |
| 表单字段：6 种类型逐一校验（数字只收 ASCII，日期校验真实日期，select 必须是选项之一） | `FormSpec.kt:14`、`:51-100` |
| 行操作：按 `send` 取行里的字段原样发送；缺任何一个就不发 | `FormSpec.kt:115-124` |
| 标签译文三层，按顺序：① 手机自带的词表 `assets/i18n/zh.json`；② app 自己的 `[i18n]`；③ PC 机器翻译（`POST /api/i18n/batch`，按工作区和语言缓存）。手机词表**优先于** app 自己的译文 | `Tr.kt:171-178`；`PcWords.kt:122`；`docs/APP-DEVELOPMENT.md:391-392` |
| 首页面板（另一份契约 `[[contributes.hub.panel]]`）：只画 5 种渲染器（`stat-tile`、`tiles-row`、`plain-list`、`task-list`、`countdown-tile`），PC 一共有 22 种；其他渲染器、标了 `unavailable` 的面板都**直接跳过**；优先级 ≥ 150 的不画；最多 8 个面板、每个 5 行 | `HubPanels.kt:20`、`:23-24`、`:38-53` |
| **native 入口各自调用一组写死的路由**，不经过目录：阅读器约十几条 `/reader/api/...`（原件、批注、进度、导入、高亮），笔记 `/notebook/api/{tree,save,resolve,backlinks,mobile-note,mobile-source,mobile-search}`，论文 `/library/api/papers`；首页还调 `/hub/api/panels`、`/api/vault/file` | `MainActivity.java`、`NotesActivity.java`、`NoteEditorActivity.kt`、`OriginalReaderActivity.kt` |

### 2.3 网页 auto-UI 怎么画

`emptyos/web/auto_ui.py`。只用于**没有 `pages/` 目录**的 app（`server.py:1997-1998`），带 `template` 或 `mount_external` 的 app 也不用它（`server.py:2039-2063`）。生成页面时拿到该 app 的**全部**路由，不过滤 operator 路由（`server.py:2068`）。

| 行为 | 位置 |
|---|---|
| 按路由**路径里的词**分类：含 `stats`/`status`/`summary` 的 GET 算统计，含 `list`/`entries`/`items`… 的 GET 算列表 | `:34-59` |
| 列表、详情、删除、新增、修改按路径配对成「集合」；名字不像列表的 GET（「data」类）也可以当集合的基础路径 | `:138-222`、`:161` |
| 新增表单的字段**按路径猜**；只有 `[collection]` 声明、且新增路由正好是 `/api/items` 时才用真实字段类型 | `:62-95`、`:279-284` |
| 统计卡：把返回对象的标量字段铺成卡片 | `:488-505` |
| 列表用 `EOS_UI.entityList`，但不传 `titleField`，所以标题按 `title`/`name`/`label`/`id` 猜，猜不到显示「(untitled)」 | `:509-514`；`emptyos/web/static/eos-components.js:3129-3131` |
| 删除：有配对的 DELETE 路由时每行一个删除按钮 | `:187-195`、`:509-514` |
| 修改（PUT）：识别了但**不画** | `:207-213` |
| 其余每个路径里没有 `{` 的 POST，不论叫什么，都成一张「Run」卡，结果原样显示为 JSON | `:304-312`、`:353-373`、`:534-551` |
| 其余 GET 成「Data」卡，点开显示 JSON | `:375-387`、`:553-562` |
| 页面底部的事件条：实时显示 app 声明的事件 | `:564-574` |
| 页面标签经网页的 i18n 层运行时机器翻译（`eos-i18n.js`，由 `eos.js` 加载），auto-UI 页面也在内；不读 app 的 `[i18n]` | `emptyos/web/static/eos.js:2157-2166` |

### 2.4 会写出 `[provides.mobile]` 的生成器

app-builder 的集合脚手架给新 app 生成 `[collection]` 和一个指向 `/api/items` 的 `[provides.mobile]` 列表，而且不生成 `pages/`，所以这类 app 同时走 auto-UI 和 Android 列表：`apps/extension/dev/app-builder/collection_scaffold.py:108-118`；提示词和校验在 `prompts.py:110`、`verify.py:120-125`。

## 3. 能力兼容矩阵

这张表只管**声明出来的形状**（`list` 及其部件）。native 入口的能力（笔记编辑、阅读器）见 §2.2 最后一行，以及 Outbox 自己的删除（`FormScreen.kt:282-286`），不在表里。「声明」一列说的是 `[provides.mobile]` 能不能表达这件事。Windows 原生客户端还不存在，那一列写的是它要画什么。

| 能力 | 声明（协议 v2） | Android | 网页 auto-UI | 网页自定义页 | Windows 原生（待建） |
|---|---|---|---|---|---|
| 列表 | ✅ `list` + GET 路由 | ✅ 整份拉取并缓存；出错时显示成离线（G14） | ✅ 按路径猜 | 各 app 自己做 | 须按声明画 |
| 行标题 / 副标题 | ✅ `title_field` / `subtitle_field` | ✅ | ⚠️ 不读声明，标题靠猜 | 自己做 | 按声明 |
| 详情 | ⚠️ 只有字段名列表，没有显示名 | ⚠️ 用字段名当标签，不翻译 | ⚠️ 识别详情路由但不画 | 自己做 | 按声明；需要显示名（G3） |
| 列表内搜索 | ❌ 不可声明 | ⚠️ 客户端只搜标题和副标题 | ❌ | 自己做 | G6 |
| 分页 / 排序 / 筛选 | ❌ | ❌ 整份拉取 | ❌ | 自己做 | G6 |
| 新建表单 | ✅ `create`（v2） | ✅ 列表页和首页都有入口；画不了时悄悄不画（G13） | ⚠️ 字段靠猜 | 自己做 | 按声明 |
| 字段类型 | ⚠️ 6 种 | ✅ 6 种全画 | ⚠️ text/number/select（猜）；`[collection]` 时用 SDK 列类型 | 自己做 | 6 种；其余见 G4 |
| 必填 / 选项校验 | ✅ | ✅ 客户端校验 | ⚠️ | 自己做 | 按声明 |
| 离线新建 | ✅ `offline = "queue"`，路由必须幂等 | ✅ Outbox + Idempotency-Key | ❌（网页的离线写入队列是另一套白名单，`emptyos/web/static/eos.js:481` `OFFLINE_WRITE_ROUTES`，与声明的 `offline` 无关） | 部分，按该白名单 | Windows 本机即权威，不需要队列 |
| 行操作 | ✅ `actions`（v2），最多 4 个，可带确认 | ✅ 详情里的按钮；不进队列；画不了时悄悄不画（G13） | ❌ | 自己做 | 按声明 |
| 编辑已有对象 | ❌（只能借行操作发固定字段） | ❌ | ❌（PUT 识别但不画） | 自己做 | G1 |
| 删除 | ❌ | ❌ | ✅ 有 DELETE 路由时每行一个删除按钮 | 自己做 | G2 |
| 统计卡 | ❌ | ❌（首页面板的 `stat-tile` 是另一份契约） | ✅ 按路径猜 | 自己做 | G5 |
| 独立操作（不属于某行） | ❌ | ❌ | ✅「Run」卡，结果显示为 JSON | 自己做 | G5 |
| 原始数据查看 | ❌ | ❌ | ✅「Data」卡 | 自己做 | 不需要 |
| 原生专用页 | ✅ `native` 三个入口 | ✅ 阅读器、笔记、论文，各自调用写死的路由 | 不适用 | 不适用 | 需要各自的原生实现，另立项 |
| 首页面板 | 另一份契约（`[[contributes.hub.panel]]`） | ⚠️ 22 种渲染器只画 5 种，其余跳过（G9） | 不适用 | ✅ hub / portal 全部渲染器 | 待定 |
| 未声明的 app | — | ❌ 完全不出现，也不提示（G12） | 不适用（网页全覆盖） | ✅ | 须显示「此设备暂不支持」（G12） |
| 协议协商 | ✅ 条目和部件都带 `min_shape_protocol` | ⚠️ 条目画不了有提示；部件画不了没提示（G13） | 不适用 | 不适用 | 必须声明自己支持的协议 |
| 权限 | ✅ 拒绝 operator 路由 | ✅ 声明的形状只调目录里的路由；native 入口调自己写死的路由 | ❌ 页面画出全部路由，含 operator 路由；调用时，标了 `operator=True` 的路由在 user 姿态下才会被拦 | 路由自己标 `operator=True` | 同服务端 |
| 译文 | ✅ app 可自带 `[i18n]`（6 个 app 目前都没有） | ✅ 手机词表 → app 译文 → PC 机器翻译 | 运行时机器翻译，不读 `[i18n]` | 运行时机器翻译 | 同 Android |
| 工作区隔离 | ✅ `X-EmptyOS-Workspace` | ✅ | 不适用 | 不适用 | 本机直连，按需 |
| 拒绝原因可见 | ✅ 目录 `errors` + syslog | ⚠️ 条目有卡片；部件、首页面板、列表错误都没有（G9、G13、G14） | 不适用 | 不适用 | 须全部可见 |

## 4. 现有的 6 份声明，以及以后必须保持的行为

K1（网页按声明渲染）、K2（Android 骨架）、K3（Windows 骨架）都不能让下面这些行为倒退。

| App | 形状 | 声明内容 | 必须保持 |
|---|---|---|---|
| quick-action | `list` v2 | `GET /api/list`，标题 `text`、副标题 `timestamp`、详情 `timestamp`、`tag`；`create` → `POST /api/add`，`offline = "queue"`，字段 `text`（long-text，必填）、`tag`（text） | 离线可记；重发不重复（`/api/add` 是 `idempotent=True`，别名 `/api/capture`、`/api/save` 不是，见 A2 §3.1）。列表路由默认只给最新 50 条（`apps/public/core/quick-action/app.py:313-318`），手机却显示「N 条」，像是全部（G15） |
| task | `list` v2 | `GET /api/list`，标题 `text`、副标题 `due`、详情 `due`、`actionability`、`file`；`create` → `POST /api/add`，`offline = "queue"`，字段 `text`（必填）、`due`（date）；行操作「Mark done」→ `POST /api/complete`，发送 `file`、`line`、`text`，带确认 | 完成按「文件 + 行号 + 正文」核对，正文变了就拒绝；不进队列。行号身份的问题见 A2 §2；S1 定了稳定 ID 后这个 `send` 要改（G11）。`/api/list` 带了不认识的 `?filter=` 会回 `{"error": ...}`（`apps/public/core/task/app.py:507-516`），手机会显示成离线（G14） |
| projects | `list` v1 | `GET /api/list`，标题 `name`、副标题 `status`、详情 `status`、`deadline`、`progress` | 只读 |
| reader | `native` v1 | `entry = "reader"` | 阅读器入口，及其写死的路由集合（§2.2） |
| notebook | `native` v1 | `entry = "notebook"` | 笔记编辑，及其路由集合（S4 的指纹保护在 `/notebook/api/save`） |
| library | `native` v1 | `entry = "papers"`，`online_only = true` | 离线时不出现（文档写明的行为；G8 只是一个改动建议） |

**译文的兼容约束：** 6 份声明都没有 `[i18n]`，它们的标签（「Inbox」「Capture」「Mark done」、确认文字等）靠手机自带的 `zh.json` 翻译。`tests/test_unit_android_i18n.py::test_every_app_name_the_pc_can_send_has_a_chinese_entry` 要求每个移动标签在那里都有条目；同一文件还为 task、quick-action、notebook 的拒绝提示保留了译文（`PC_SOURCES`）。所以**改一个标签、或改一条路由的错误提示**，就要同时改手机词表，否则这个测试失败、手机显示英文。

三个 `list` 路由都返回裸数组：`apps/public/core/quick-action/app.py:313-318`、`apps/public/core/task/app.py:525-528`、`apps/public/standard/projects/app.py:110-113`。

## 5. 缺口（显式说明，不能静默降级）

### 5.1 声明表达不了的

| # | 缺口 | 现状 | 影响 |
|---|---|---|---|
| G1 | **编辑已有对象** | 声明里没有；只能借行操作发固定字段 | 任务改截止日、随手记改正文，在 Android 和 Windows 都做不了 |
| G2 | **删除** | 声明里没有；auto-UI 能画但不读声明 | 同上；一旦加上，必须带对象基准（A2 §5、S2） |
| G3 | **详情字段的显示名** | 只有字段名，Android 直接拿字段名当标签（`actionability`、`file` 原样显示），也不翻译 | 用户看到的是内部字段名 |
| G4 | **字段类型** | 6 种。SDK 注册了 21 种列类型（`emptyos/sdk/column_types.py`），multi-select、link、person、attachment 等在表单里都画不了。`long-text` 是移动端独有的，SDK 没有这个名字，网页表单组件把同一种字段叫 `textarea`（`eos-components.js:3380`、`:4754`）；`mobile_catalog.py:75` 的注释说「名字就是 SDK 的列类型」，对 `long-text` 不成立 | K1 收敛时三套类型名要对齐 |
| G5 | **统计卡、独立操作** | 声明里没有；auto-UI 靠猜路径来画 | 「一份声明」要覆盖 auto-UI 现有能力，就得能声明这两样 |
| G6 | **分页、排序、筛选、服务端搜索** | 没有；Android 整份拉取 | 任务这种上千条的列表，手机端全量下载 |
| G7 | **网页不读声明** | auto-UI 按路由名字猜；自定义页面完全独立 | 「一份声明，三个界面」现在只在 Android 成立；K1 的范围见 §1 |
| G11 | **对象身份** | `send` 发的是 `file`、`line`、`text`；没有对象 ID 字段的概念 | 等 S1 定任务 ID；契约要加一个「哪个字段是对象 ID、哪个是基准版本」的声明，S2/S3 才能用 |

### 5.2 Android 悄悄丢能力或把错误藏起来的

| # | 缺口 | 现状 | 影响 |
|---|---|---|---|
| G8 | **`online_only` 离线时直接隐藏**（改动建议，不是违规） | `MainActivity.java:698`，这是 `docs/APP-DEVELOPMENT.md` 写明的行为 | 用户离线时找不到论文入口，也不知道为什么；可考虑改成显示「需要连接 PC」 |
| G9 | **首页面板跳过画不了的渲染器** | `HubPanels.kt:46`，22 种只画 5 种，其余没有提示；标了 `unavailable` 的面板也直接跳过 | PC 新增一种渲染器，手机上的面板悄悄少一块 |
| G10 | **列表状态行永远写 read-only** | `MobileListActivity.java:159` | 有新建表单和行操作的列表（task、quick-action）也显示「只读」 |
| G12 | **未声明的 app 在手机上不存在** | 目录只带声明了的 app（`mobile_catalog.py:235`），手机没有「此设备暂不支持」 | 规范 §3、§5 要求的「显示支持状态和原因」现在没有任何实现 |
| G13 | **画不了的部件悄悄不画** | 表单字段类型不认识或部件协议太新时，`FormSpec.create()`/`actions()` 直接跳过（`FormSpec.kt:127-133`），「＋」按钮和行操作消失，首页卡片写「Read-only」 | PC 给表单加一种新字段类型，旧手机上整个新建功能就无声无息地没了 |
| G14 | **列表出错显示成离线** | `MobileListActivity.java:137` 抛出的格式错误被 `:147-148` 接住，显示「离线 · 缓存列表」 | PC 已连上但路由出错时，用户以为是网络问题 |
| G15 | **服务端截断不告诉手机** | quick-action 列表默认 50 条（`app.py:313-318`），手机按收到的条数显示「N 条」 | 用户以为收件箱只有这些 |
| G16 | **首页面板的上限不提示** | 最多 8 个面板、每个 5 行（`HubPanels.kt:23-24`） | 超出部分无声地不显示 |

## 6. 契约规则（三端共同遵守）

这些规则一部分已由服务端或 Android 执行，一部分是现状违反、要在 K1/K2/K3 补上的（标注了缺口编号）。Windows 客户端和 K1 的网页渲染按这些来做。

1. **声明是唯一来源。** 一个 app 的常见形状只写在 `[provides.mobile]` 里，三个界面各自渲染，不各写一份界面描述。复杂页面（编辑器、阅读器、工程视图）走 `native` 或网页自定义页，不硬塞进声明。
2. **声明出来的形状只调目录里的路由。** 客户端不能为声明的形状自己拼 URL，operator 路由永远不进目录。`native` 入口不受这一条约束：它们各自调用一组固定的路由（§2.2），这组路由属于该原生实现的契约，改路由就要同时改客户端。
3. **协议向前兼容，画不了的要说出来。** 新增 kind、部件或字段类型时，提高 `SHAPE_PROTOCOL`，并标上 `min_shape_protocol`。客户端遇到画不了的**条目**显示原因（现状已做到）；遇到画不了的**部件**，也要在原位置显示「此功能需要更新」，而不是让按钮消失（现状违反，G13）。两端协议号由 `tests/test_unit_mobile_catalog_sync.py` 保持一致；Windows 客户端加入后也要进这个测试。
4. **离线资格写在声明里，并且有前提。** 只有 `create` 能 `offline = "queue"`，而且路由必须 `idempotent=True`；行操作永远在线执行；`native` 用 `online_only` 说明。不能因为离线就跳过确认。
5. **标签用英文写，译文三层兜底。** 手机词表、app 自带的 `[i18n]`、PC 机器翻译依次使用；一个 app 的译文只作用于它自己的标签。改标签要同步改手机词表（§4）。
6. **缺少支持要说出来。** 某个界面画不了一个东西时，显示「此设备暂不支持」或「需要更新」和原因；列表出错不能说成离线；被截断的列表要说明（现状违反：G9、G12、G13、G14、G15、G16）。
7. **权威版本规则先于形状。** 形状只描述怎么画；写入的版本保护（对象 ID、基准）由 S2/S3 定，形状契约届时增加相应字段（G11），不另造第二套写入规则。

## 7. 命名（可选决策，不阻塞后续行）

现名 `[provides.mobile]` 已经不只服务手机：按 §6 规则 1，它也是网页和 Windows 的来源。改不改名由 Bin 决定。候选：

| 候选 | 冲突检查 | 说明 |
|---|---|---|
| 保留 `[provides.mobile]` | — | 零迁移成本；名字和用途不完全一致 |
| `[provides.shape]` | 在 `apps/`、`docs/`、`emptyos/` 里没有找到同名声明 | 和代码里已有的「shape protocol」「ShapeRegistry」一致 |
| `[provides.surface]` | 没有同名的表，但「surface」已经有别的意思：51 个 manifest 的 `[[provides.verbs]]` 里有 `surfaces = [...]`（`emptyos/sdk/verb_registry.py:41-68`） | 意思冲突，不推荐 |

改名要一起改的地方：服务端同时接受新旧两个键（至少一个版本）；两个发布者（`/api/mobile/catalog` 和 `/api/apps`）；6 份 manifest；app-builder 的三处生成和校验（§2.4）；`docs/APP-DEVELOPMENT.md`；`scripts/check_mobile_shapes.py`；用到这个键的测试（`tests/test_unit_android_i18n.py`、`test_unit_check_mobile_shapes.py`、`test_unit_mobile_catalog.py`、`test_unit_mobile_catalog_sync.py`、`test_unit_mobile_catalog_parts.py`、`test_unit_app_builder_mobile_verify.py`、`test_unit_app_builder_collection_scaffold.py`）。Android 读的是目录 JSON 里的 `"mobile"` 键（`mobile_catalog.py:220-223`），这个键也要决定改不改。

## 8. 未核实

- `scripts/check_mobile_shapes.py --live` 现在对 6 份声明的结果：没有运行。
- 阅读器 native 入口调用的路由，只确认了大致范围（约十几条 `/reader/api/...`），没有逐条列出。
