# 地图启动与 Agent 更新

基础地图与账号服务使用 Python 3.10 或更新版本；游戏另需 Node.js 24 或更新版本，并在 `agent-runtime` 目录安装锁定的 DeepSeek Harness 依赖。

在 `map-site` 文件夹打开终端：

```powershell
python server.py --game --game-budget 200 --game-budget-approval user-20261021-200
```

浏览器打开 `http://127.0.0.1:8787/`。关闭终端或按 `Ctrl+C` 停止。其他本地项目占用该端口时追加 `--port 8788`。本地服务绑定 `127.0.0.1`；现有云端继续由回环服务与8080站点提供访问。

### NPC 照片

安装 Pillow 和仓库根目录的 [Chrome 生图连接器](../../image-browser/README.md)。所有新增照片使用当前账号的[固定 ChatGPT 对话](https://chatgpt.com/c/00000000-0000-4000-8000-000000000000)，不再请求 Seedream。保持 Chrome、ChatGPT 登录和天康陆白登录，在管理台“模型用量”的“生图连接”中连接。候选人物与尚未唤起的熟人不提前生成。

服务器默认提供 `chatgpt-chat-browser` 队列；发布时安装器使用 `--browser-images`，只安装锁定的 Pillow，并写入独立 `image-browser-runtime.env`，不读取或挂载火山凭据。旧运行配置保留供版本回滚。本地浏览器生图验收使用 `--port 8769`；连接器只允许既有北京站点与该本地地址。

`npc_portrait_jobs` 保存人物资料哈希、任务编号、发送阶段、灰度 PNG 和校验和；`image_browser_bridge` 绑定唯一浏览器客户端与固定对话，串行领取任务。发送前保存任务，重启后先核对原消息，发送不明时暂停并要求确认未发送，禁止自动重复生成。完成回执按任务、人物资料与图片哈希幂等处理。照片读取沿用原档案授权，`portraitRevision` 驱动头像更新。结束游戏后已发送任务可完成缓存，后续相同人物资料再次出现时复用，不重新生成。`npc_portrait_calls` 记录浏览器生图 API 费用为 0，旧费用账本及待核预留保留。

```powershell
npm run validate
npm test
npm run test:frontend
npm run build
# 验收静态构建产物
python server.py --root dist --port 8788
```

`npm run build` 生成 `dist/`，包含网页资源、原始基底 `data/map.json`、`data/buildings.json` 和本说明。原始 PSD、`sources/`、版本历史、脚本、测试和私人数据库不会进入静态构建。构建失败时保留上次成功的 `dist/`。修改完成并通过本地测试和真实浏览器验收后，沿用既有发布流程更新北京8080站点；具体目标见 `deploy/DEPLOYMENT.md`。

## 招募与人物库

华育宾馆（`tk-012`）一层高级酒吧提供学生、考生；扶桑劳务市场（`tk-065`）提供建筑、装修、搬运与临时工；樱文公园（`tk-050`）提供失业者、流浪者与公园住客。三个地点共用地点弹窗的招募区，每处四个人选。关闭窗口、刷新、切换玩家不会重抽。仅在人物直接对话中达成实际招募后，总导演核对原始邀请和本次本人答复，登记上下级关系，并补这一个空位。未谈妥的条件、普通交易及被要求复述同意不算招募。

`GET /api/game/recruitment?placeId=...` 只读公开卡片；`POST /api/game/recruitment/visit` 幂等补齐四席。读卡片不自动认识人物；对话、照片沿用角色绑定及当前场次授权。其他玩家的招募记录和私人对话不在卡片中返回。

全部实际生成的 NPC，包括开发与云端验收人物，保存于独立私人 `npc-library.sqlite3`。本地统一在 `.accounts/`，正式站点在 `/var/lib/tiankang-map-accounts/`；游戏结束、场次清空和代码发布均保留。人物库只存独立档案、公开资料和照片，不携带上一局的关系、记忆、招募结果或对话。相同人物档案与照片按哈希去重；新局及补位先选符合地点的人选，排除本局已使用或同名者，库存不足才调用人物生成。历史游戏数据库和完整归档可导入；已付费且完整的人物稿也会回收，空的附加字段不触发重新生成。

```powershell
python npc_library.py --library .accounts/npc-library.sqlite3 --import-tree .accounts
```

发布包携带私人库快照，云端合并而不覆盖原库。云端验收生成的人物先保存到长期私人目录，再清理验收场次。现有照片直接复用，缺少照片时进入固定 Chrome 生图队列；新照片完成后回存人物库。

## 游戏场次、日志与复盘

`/api/game/bootstrap` 的 `game` 包含 `status`（`not_started/running/paused/ending`）、`paused`、`sessionId`、`sessionNumber` 与开局时间。管理员通过 `/api/admin/game/pause`、`resume`、`end` 提交 `{requestId}`；重复请求沿用首次结果。暂停停止游戏推进，管理员编辑继续可用。结束等待当前 Agent 请求结算，再生成日志并恢复开局快照；写盘失败则保留当前游戏并暂停，重试可继续。

完成场次保存在 `game.sqlite3` 的 `game_sessions`，`game-logs/session-<ID>.json` 是内部精简归档。开发者下载的是单个 UTF-8 `.txt` 文件，内容以新闻、玩家与秘书、人物通信及 Agent 对话正文为主，保留相关人物档案、事件与裁定。文本去除 Markdown、HTML 展示格式，不截断原文；地图仅保留一份最终地点、坐标及地图变更状态，不重复原始来源文档或瓦片配置。模型系统提示词、完整上下文、流式轨迹、账号头像和请求去重记录不进入归档。照片按内容哈希复用独立私人资源，不嵌入 JSON 或文本日志。

旧版归档在启动时自动迁移一次，迁移前将原始字节按原 SHA-256 保存在私人 `game-logs/legacy/<ID>-<SHA>.json.gz` 中。新文件与数据库归档仍校验 SHA-256；文件缺失可从数据库恢复。发布前还沿用既有数据库备份流程。账号凭据和会话令牌不进入归档。

管理员从“日志与复盘”下载日志，接口为 `/api/admin/game/sessions/<ID>/log`，返回 `text/plain; charset=utf-8`。登录玩家从 `/replay.html` 查看已结束场次。`/api/game/replays` 只读场次摘要；`/api/game/replays/<ID>` 默认返回40条记录，可用 `view=timeline/news/conversation/characters`、`type`、`actor`、`q`、`cursor`、`limit` 查询。服务端保存分页与搜索索引，不在每次列表、翻页或搜索时解析整局归档。长正文由 `/<ID>/entries/<序号>` 按需读取，照片由 `/<ID>/assets/<SHA>` 在登录后读取。未结束场次不公开复盘。

结束清空认领、记忆、计划、任务和对话，恢复本轮开局人物、资源及地图；保留账号、已写档案、审核结果、每日费用账本和归档。下轮重新认领人物，所有 Agent 使用新的场次会话。

## 当前世界与管理员总控台

登录后 `/`、`/index.html` 和 `/play.html` 均打开游戏界面；普通总控台已移除，构建时以 `play.html` 同步首页。导航中的“设定集查看”仍指向 `/map.html`，地图保留原图题头。角色主栏居中，四条提示以卡片显示在列表上方；设定集链接单独排列，手机提示卡为两列，搜索与筛选同排。原文字与站内设定集链接见 [README](../README.md#角色写作)。

新世界默认未开局。只有真实“陆白”账号可通过管理员总控台的“游戏开始”提交 `/api/game/admin/start`，重复提交沿用同一开局状态；状态保存在私人游戏数据库。`/api/game/bootstrap` 返回 `game.started` 与 `game.startedAt`。开局前，首页在压暗的游戏界面上居中显示对话框，标题和“进入角色系统”按钮居中；背景展示地图及游戏栏位，禁止点击和键盘操作。认领、玩家指令、NPC行动及新闻推进由服务端阻止，任务保留；网站导航、管理员入口、管理员 Agent、档案审核和世界编辑继续可用。前端轮询确认开局后移除遮罩，开放角色认领或恢复已绑定游戏。

仅“陆白”账号可从左侧导航进入管理员总控台。管理员可查看玩家与 Agent、Agent 之间的对话及对应回应，以及模型用量、错误和任务记录，修改、删除、审核任何作者的角色档案，编辑地点文本和地图，处理明确请求人为介入的管理员裁决及真实模型费用。普通行动由总导演裁定，旧普通待决事项恢复导演审核。管理员 Agent 在宽屏常驻右侧，手机由“管理员 Agent”按钮打开右侧抽屉，切换管理页签保留会话。管理员与导演、秘书、NPC、新闻共五类 Agent，使用同一 DeepSeek Harness 服务；真实模型每日预算200元、单次上限0.5元。每项任务最多三笔模型请求，技能、查询、提案检查和提交合计受同一单次上限约束；最后一步仅可提交。

### 行动与持续事务

`agent-runtime/world-contract.json` 是 Node 与 Python 共用的提案、裁定及规划协议。总导演为行动返回结果、依据、难度、耗时、定性成本和实际变化；服务端原子校验并提交。游戏不设置数值预算或资源余额门槛，旧金额记录只供历史兼容，不再扣账或阻断执行。`game_adjudication.py` 保存本轮跨人物的难度先例；同类同难度须比较已有裁定，成本差异引用当前事实。执行前核对人物、地点和裁定依据，过期依据触发重新裁定。

选角页面使用可搜索单选卡片；地图从隐藏状态首次显示时重新适配有效尺寸，切换手机面板保留地图位置。任务面板按 `player_tasks` 的真实委托显示活动事项和已结束结果。秘书在 `playerTaskVersion=1` 时通过 `workItem` 识别新目标、沿用既有目标或保留普通问答；补充内容、确认方案、查询进展、导演补正、自动续办和计划检查共用同一任务身份。内部 `tasks` 继续记录逐次执行，管理审计与费用结算保留；提交聊天本身不增加玩家任务。待补充与等待实际进展分别保留，实际完成后才进入历史。

已实际发表的广告或公告通过 `publication` 保存本人、稿型、具名渠道和完整原文，由导演批准并派发新闻主笔，再经新闻审核送达。拟稿、递交、受理与排期不冒充已发表；普通广告同样进入新闻流。已发表稿件不能取消送达，新闻正文保留确认原文；失败时先送达同一事件的原文简讯，重试替换原记录，不重复执行投放。发表同时触发相关事件与持续事项检查。私人准备与私人通信沿用原有知情范围。

`game_progression.py` 保存项目、约定、机构事务、导演议程和游戏时钟。长期事务支持进行、阻塞、完成、取消及前置条件；到期或相关来源更新后持久派发检查，重启后继续，暂停时不推进，场次结束后进入归档并清理。私人对话先保留原话，必要时登记延后考虑，再由人物自行判断；导演的全知理由留在管理审计中，发给人物的任务只引用其可知来源。

`game_queries.py` 在与任务上下文相同的数据库快照中构造授权记录库；初始提示只提供当前工作集。`inspect_records`、`query_context` 可按分类、关键词或稳定编号补读原文，超长记录支持分段；`check_action` 预检权限、对象与资源。原话按不可信内容标记，查询不能扩大人物知情范围。

`participants` 与 `relatedActorIds` 只列实际人物；机构、势力和地点归入 `intent.targetIds`。秘书提交时即核对对象类型：已知机构或地点误填在关联人物中时，保留其目标含义并归回目标字段，不创建人物或认识关系；无法确认的人物引用交回同一阶段补正。补正仅接收本阶段的具体校验项目，导演的私有理由不会传给秘书。仍无法完成时，玩家收到具体障碍和后续办法。

运行器最多并行处理三项任务，同人物依次处理，玩家交互优先且后台事务轮换。查询增加授权资料时，在原单次费用上限内减少后续可选查询次数，保留完整事实与既定输出容量；最终一步只提供提交工具。已确认事件的新闻深稿失败或等待预算时先发布事实简讯，深稿保留重试；后续成功用深稿替换简讯，避免重复新闻。

角色档案只有经陆白审核通过的当前修订才有效；同一角色有多份档案时，管理员明确选择一份定档。档案修改后重新审核，有效档案同步到人物及后续 Agent 上下文。默认角色也可填写原创档案标题，与原角色标题并排展示；“自行创建角色”为角色页的独立主操作。

网站首次初始化时将原始 JSON 基底导入私人 `game.sqlite3`。此后地图、地点和绘图从数据库的有效世界快照读取；修改基底 JSON、重新构建或切换网页 release 不覆盖这些持久编辑。当前内容修改使用管理员总控台或受控 API。本说明后续 `manage.py` 命令用于原始基底的来源整理、校验与构建。

地图编辑支持画笔、遮盖、矩形、椭圆、文字、地点坐标、图片放置及“替换整张底图”。PNG 可直接上传，最多32 MiB、1.2亿像素；JPG/WebP在浏览器转换为PNG后上传。绘图和图片叠加在原始瓦片之上，原始 PSD、瓦片及历史快照保留。删除地点可同时遮盖原建筑图形和印字，并清除人物指向该地点的位置；恢复地点会恢复原状态并移除相应遮盖。历史恢复覆盖地图、地点和绘图，生成新的递增版本。

世界编辑按读取时的内容版本提交，整批原子执行，使用请求标识防止重复提交，并保存完整快照、SHA-256和操作记录。游戏事件版本与地图内容版本分别维护。管理员 Agent 使用同样的版本和权限验证；每组操作有持久执行记录，完成消息由引擎根据实际结果生成。

## 数据与 PSD 的关系

- 原始 PSD 是底图的保真来源，保留在原项目中。转换得到的多级瓦片放在 `public/`，网页按视野加载瓦片。更新建筑文字或状态无需重新生成瓦片。
- `data/map.json` 保存原始基底的原生像素宽高和渲染元数据；运行中的地图设置取自数据库有效快照。
- `data/buildings.json` 是原始建筑目录；`position.x/y` 和 `bounds` 都使用原图像素，原点在左上，x 向右、y 向下。窗口尺寸和缩放比例不会改变这些坐标。管理员编辑沿用这套坐标。
- `position` 为主要热点位置；`bounds` 为可选矩形 `[x0,y0,x1,y1]`。同一资料对应多个真实地点时，`anchors` 数组逐处保存稳定 `key`、`position`、`bounds` 及可选 `labelBounds`；修改坐标应同步更新主要位置和相应 anchors。不确定实体地点应保留 `position:null`，记录 `locationEvidence`，列入待定位清单。不得用猜测坐标冒充已核实位置。
- `kind` 区分 `building`、`area` 实体地点与 `region`、`district` 区域综述。区域综述可以不设置单点，用可选 `focusBounds` 提供浏览范围，不会被当作漏匹配建筑。概览范围不等于精确行政边界。
- `labelMode:"base"` 表示名称已经画在 PSD 底图中，网页不重复画标签；`"overlay"` 表示需要网页绘制名称；`"none"` 表示不显示额外名称。修改地点名称后，可在管理员地图编辑中遮盖旧字、添加新字。
- 基底 `status` 可取 `visible`、`hidden`、`destroyed`；运行世界另有 `deleted`。隐藏用于暂不展示，毁坏用于保留剧情状态；删除可同时处理原图形和印字。原始图文与照片文件保留。
- `section`、稳定 `id`、名称、完整介绍、照片、来源和定位依据都与底图分开保存。`id` 用于程序引用和历史追踪，不能用 `update` 改名；建筑展示名称可随时修改。
- `photos[].src` 指向 `public/` 内实际存在的本地图片，例如 `/photos/003.png`。原 Notion 图片 URL 存在 `photos[].source` 中用于追溯，即使临时 URL 过期，本地照片仍可使用。`source` 和图片的 `source` 可以是来源字符串或来源对象。

`manage.py` 的基底回滚范围为整个 `buildings.json`，包括建筑坐标、状态、介绍、图片引用和导入元数据；原始 PSD、瓦片、`map.json` 和图片文件分别保留。新增照片使用新文件名，保留历史照片以便恢复。运行世界的完整回滚使用管理员总控台历史快照。

## 原始基底：先读版本

命令输出均为 JSON，成功退出码为 `0`，校验、版本冲突、锁冲突等错误退出码为 `2`。全局 `--root` 参数必须放在子命令前。

```powershell
python scripts/manage.py validate
python scripts/manage.py validate --strict-locations
python scripts/manage.py list
python scripts/manage.py list --unmatched
python scripts/manage.py list --section "东区"
python scripts/manage.py show BUILDING_ID
python scripts/manage.py history
```

普通 `validate` 会分别统计建筑、实体区域、区域综述、全部热点与去重照片，完整列出未定位实体 ID 和缺少介绍、照片的警告，不会默默丢弃条目。`--strict-locations` 要求每个实体地点都有位置；`region`、`district` 综述不要求单点。坐标填写本身不等于已人工证实，定位依据也须核对。独立 `referenceMaps` 和每张图片可选的 `thumbSrc`、`displaySrc` 也必须指向真实本地文件。

## 原始基底：修改建筑

1. 用 `show` 读取建筑和当前 `revision`。
2. 准备 UTF-8 JSON 文件，包含要替换的建筑字段。
3. 使用刚读到的 `--expected-revision` 提交。
4. 执行 `validate`，构建并核对原始基底。已有运行世界的内容编辑使用管理员总控台。

例如 `patch.json`：

```json
{
  "description": "更新后的完整介绍。\n\n可包含多段文字。",
  "position": {"x": 1200, "y": 850},
  "locationEvidence": {"method": "PSD text layer", "layerId": 123, "note": "已与原图核对"}
}
```

```powershell
python scripts/manage.py update BUILDING_ID --file patch.json --expected-revision 1 --actor source-editor --message "原始资料校对"
```

这里的 ID、坐标和版本号仅为命令格式示例，请替换成实际值。补丁采用**建筑顶层字段替换**：没有写出的字段保持不变；`photos` 数组和 `position`、`locationEvidence` 等对象整体替换，不做递归合并。`position:null` 明确设置为待定位。拼错字段、删除必需字段、改变 ID 或无效值会被拒绝。已有的额外导入字段可保留和更新；要扩展新字段，先更新目录的数据约定及前端用途。

每次写入必须提供读取时的版本号。如果其他 Agent 已经先写入，工具会报 `Revision conflict`，不会覆盖对方改动。重新读取、核对差异后再准备补丁；不要盲目将版本号改成最新值重试。

## 原始基底：新增、删除与恢复

新增文件必须是一个完整建筑对象，例如：

```json
{
  "id": "building-new-001",
  "name": "新建筑",
  "section": "所属区域",
  "description": "经用户确认的建筑介绍。",
  "photos": [{"src": "/photos/new-building.png", "source": "原始来源 URL 或说明"}],
  "source": "Notion 条目 URL 或其他经过核实的来源",
  "position": null,
  "bounds": null,
  "status": "visible",
  "labelMode": "overlay",
  "locationEvidence": {"method": "unmatched", "note": "等待与 PSD 核对"}
}
```

先将真实照片放入 `public/photos/`，再运行：

```powershell
python scripts/manage.py add --file new-building.json --expected-revision 2 --message "新增经确认的建筑"
# 默认软删除：将 status 设置为 hidden，保留全部资料
python scripts/manage.py delete BUILDING_ID --expected-revision 3
# 硬删除：移除目录条目，历史快照和照片仍保留
python scripts/manage.py delete BUILDING_ID --hard --expected-revision 4
python scripts/manage.py history
# 将建筑目录恢复为 revision 2 的完整内容，提交为新的 revision 6
python scripts/manage.py rollback 2 --expected-revision 5 --message "撤销本轮剧情变更"
```

回滚是整个建筑目录的恢复，会覆盖目标版本之后的所有建筑变更。需要只撤销一栋建筑时，查看历史快照中的该条目并使用 `update` 提交对应字段。隐藏建筑可通过 `update` 设置 `status:"visible"` 恢复。重复提交没有实际变化的内容不会增加版本。

## 原始基底：校验、持久化与并发

每次提交先检查完整候选目录：必需字段、唯一稳定 ID、合法状态与标签模式、有限数值、地图边界、矩形范围、本地照片存在性和来源信息。外部 `photos[].src` URL、路径穿越、缺图、NaN 和无穷值都会被拒绝；原始来源 URL 允许保存在 `source` 中。校验失败、版本冲突和锁冲突均不修改基底目录或提交新历史版本。

写入使用操作系统文件锁和同目录临时文件的原子替换。锁在进程退出或崩溃时自动释放，`.manage.lock` 文件可一直保留，无需删除。`--lock-timeout 0` 可立即报告其他写者正在操作，默认等待至多 5 秒。

`history/revisions/00000001.json` 等文件各自包含完整 `snapshot`、变更 `event` 和 SHA-256 校验和。首次成功修改前自动存档最初版本。事件保存操作、操作者、备注、父版本、时间以及删除或回滚信息。基底 `buildings.json` 的版本是提交标记：若进程在存档后、切换基底文件前中断，高于当前基底版本的预备记录不算已提交，下一次成功修改可以替换该记录。已提交记录或基底文件被绕过工具改写后，校验和差异会阻止继续写入。

将原始项目数据和 `history/` 一起备份；基底编辑使用管理命令，保持 `revision` 与历史记录一致。基底文件损坏时，先备份损坏文件，再从最后一份已核实历史记录的 `snapshot` 恢复基底 JSON，之后运行 `validate`。账号、档案、运行世界、地图图片与 Agent 记录另使用 SQLite 在线备份接口备份私人数据库。

## 角色与地点关联

`public/character-presets.json` 保存38个默认角色及61条默认地点关联，地点使用 `data/buildings.json` 的稳定ID。更新关联使用独立管理命令，保留校验和、版本冲突检查及完整回滚快照：

```powershell
python scripts/manage_character_presets.py validate
python scripts/manage_character_presets.py history
python scripts/manage_character_presets.py link --file sources/character-place-links.json --expected-revision 2
python scripts/manage_character_presets.py rollback 1 --expected-revision 2
```

版本号须先读实际值。`link` 接受全部角色的完整映射，只能新增到存在且可见的地点。原有关联可以暂时指向隐藏地点，前端和接口会过滤隐藏地点；地点恢复显示后关联也恢复。历史在 `history/character-presets/`，对应依据见 `sources/character-place-links-audit.md`。构建会再次校验角色关联。

玩家在角色写作窗口展开“关联地点”，搜索并勾选多个地点；默认关联显示为固定项。角色的有效地点为默认关联与所有现存作者档案选择的并集。档案删除时同步清理其选择与关联历史，其他作者的选择保留。

登录保护的 `/api/characters/places` 返回可选地点；`/api/characters?placeId=tk-003` 只返回该地点已书写的角色。角色介绍直达链接为 `/characters.html#角色ID`，关联地点链接为 `/map.html#地点ID`。地图端按需读取角色目录，切换地点复用请求；返回地图、切换到页面或收到角色更新通知后刷新。

角色入口按最新档案数量选择界面：无档案直接写作，有档案展示介绍；登录返回与刷新保留同一规则。无档案时取消写作会关闭窗口并清除角色锚点，删除最后一份档案后进入写作。空白自建角色的删除入口保留在写作窗口；取消删除保留未保存的标题、正文和地点选择。

## 矢量地图

`data/map-vectors.json` 保存 PSD 来源、稳定图层编号、可编辑文字及路径；`public/map-vectors.svg` 为原始矢量导出。游戏、设定集与编辑器共用 `public/vector-map.js`。重新提取使用 `python scripts/vector_map.py`，依赖放在本项目私有 `.python-deps`、`.vector-deps`，不上传原 PSD 和提取依赖。原始 PSD 的 SHA-256 及图层统计见 `sources/vector-map-verification.json`。

原对象修改使用现有受控地图 API 的 `vector_edit`、`vector_restore`，遵守 `expectedRevision`、请求幂等、原子批次与历史快照。管理员地图编辑器提供选择矢量对象、移动、尺寸、颜色、文字、隐藏、恢复与导出当前 SVG；导出包括尚未保存的编辑。

`GET /api/game/map` 返回当前玩家的新闻、因果事件链、认识的人物及公开地点坐标。新闻地图信息保存在事件 `public_observation.map`，随事件与复盘归档；字段为 `placeIds`、`chain`、`impact`。持续链只引用已公开新闻事件，结束状态更新整条链。此接口不接受指定其他玩家，读操作不生成任务、人物或模型费用。

## 账号与权限

账号接口允许注册、登录、退出和头像操作；角色档案写入使用本人登录身份。`/api/admin/*` 的写操作只接受真实陆白账号，校验会话、同源请求、请求标识和对应版本；地点与地图编辑通过该受控 API 提交。`/api/world/map`、`/api/world/buildings`、`/api/world/state` 和地图图片读取均需登录。未注册的写入路径及方法返回拒绝结果。

匿名仅可读取登录页及登录所需资源。地图资料、照片、角色页和接口由服务端校验会话；角色写入使用会话用户 ID 记录作者。公开构建不含私人数据库、来源快照、历史和项目脚本。账号与角色资料保存在私人 `accounts.sqlite3`，游戏和地图编辑保存在同目录的 `game.sqlite3`；发布和回滚网页不覆盖这两份数据库。原始基底管理命令仅供本地项目维护。

## 可重复验证

`npm test` 创建并清理独立临时样例，不修改真实建筑数据。测试覆盖基底校验、并发和回滚，账号授权，档案修订审核与定档，管理员 Agent 执行记录，世界快照、地图图形和图片校验，版本冲突、批次原子性、提交中断恢复及受控 HTTP 写入。测试短暂绑定随机本机回环端口。实际地图、角色和管理员页面另进行桌面与手机尺寸的真实浏览器验收。

`npm run test:frontend` 使用纯 Node 假 DOM、Canvas 和图片加载器，运行实际前端组件代码，复现高 DPR 缓存收敛、旧瓦片异步返回、触控处理器、缩放按钮和详情遮挡布局。它不调用浏览器、不访问网络、不修改真实数据。

本次验收使用 `python server.py --port 8787`。浏览器中手动打开 `http://127.0.0.1:8787/qa-runner.html`，点击“运行全部自测”，可在同源 iframe 检查全部资料与热点、图片资源、实际页面事件处理器及桌面和手机尺寸布局；结果写在页面的 `#results` 中，也可下载 JSON。此诊断页不从地图主界面链接。合成 PointerEvent 不等于真机触控，也不能证明系统手势或真实命中测试正确，仍须实际操作验收。

手机阶段复用当前 iframe 调整为 `390 × 844`，等待响应式布局和 ResizeObserver 同步，不重新导航。“只跑手机阶段”可跳过已经完成的全量资料、图片与热点检查；JSON 的 `scope` 会明确标注 `mobile-only`，不能将这份结果单独当作全套验收。
