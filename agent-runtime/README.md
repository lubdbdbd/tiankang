# 天康游戏 agent 运行时

Node.js 24 或更新版本，官方 `@deepseek-ai/dsh` 固定为 `0.2.1-rc.2`。依赖安装：

```text
npm ci --omit=dev --ignore-scripts
node cli.mjs --check
```

Python 以子进程调用 `node /绝对路径/agent-runtime/cli.mjs`。stdin 为一个 UTF-8 JSON 对象，stdout 恰为一个 JSON 对象。CLI 的 `--check` 不读取凭据、不调用模型，核对官方 runtime、世界插件、统一合同、五个角色核心及八个情境 Skill。

游戏引擎提供 `context.gameSessionId` 以隔离每轮的全部角色会话；未开局准备使用独立 `lobby-<轮次>` 范围，该字段不进入人物可见上下文。返回值 `trace` 保存当前完整提示、系统提示、Harness 事件和工具调用，失败时随错误一起返回；唯一提供的模型凭据在导出前脱敏。引擎把这些记录写入本轮单文件日志，复盘从归档读取。

```json
{
  "role": "npc",
  "actorId": "已有稳定人物ID",
  "task": {"id": "task-id", "phase": "npc", "text": "此次任务"},
  "context": {"actor": {}, "worldRevision": 1, "knowledge": [], "plans": [], "budget": {"maxCostCny": 0.5}},
  "history": [],
  "config": {
    "secretFile": "/私有目录/tiankang-agent.json",
    "privateHomeRoot": "/私有持久目录/dsh",
    "timeoutMs": 120000,
    "maxTokens": 4096,
    "maxModelRequests": 3,
    "maxInputBytes": 131072,
    "maxCallCny": 0.5
  }
}
```

成功返回 `{output,usage,sessionId,sessionRotated,model,runtimeVersion}`。失败返回 `{error:{code,message},usage?,sessionId?,model?}`，退出码为 1。`usage` 只取官方 runtime 的 provider token 用量；`costCny` 按官方人民币价核算并向上取整到百万分之一元，`providerCostCny` 保留更精细的计算值。未知最终用量的失败不返回 `usage`，引擎保留预留费用；已确认未发送模型请求时返回零费用。模型自报用量无效。

供应方连接断开返回 `TRANSPORT`，合同拒绝返回 `INVALID_OUTPUT`；认证、额度、限流、服务错误和超时分别使用固定安全分类，不回传供应方原始错误。连接失败不自动重试，任务及先前会话保留，后续重试仍注入最新权威上下文。

私有配置支持 `apiKey`，可选 `baseUrl`、`model`、`reasoningEffort`。也支持 `DEEPSEEK_API_KEY`、`DEEPSEEK_BASE_URL`；私有配置路径环境变量为 `TIANKANG_DEEPSEEK_SECRET_FILE` 或 `TK_GAME_SECRET_FILE`。部署必须传 `config.privateHomeRoot` 或 `TK_GAME_PRIVATE_HOME` 指定可写持久目录。凭据仅进入官方 adapter 的环境，不进入模型消息。模型保持 `deepseek-flash`（`DeepSeek-V4.1-Flash-1017`），自动流程按阶段设置思考强度：秘书、接洽、汇报、新闻及普通对话使用 `low`；行动裁定、NPC 自主决策、管理和世界规划使用 `high`。角色权限、事实核验和费用限额由引擎执行。官方强度说明见 [思考模式](https://api-docs.deepseek.com/zh-cn/guides/thinking_mode/)。

`plugins/behavior-policy.mjs` 统一虚构世界的行为规则，所有角色和快捷阶段均接收；插件在每个步骤附入当前角色职责。秘书保留玩家目标及手段并交导演裁定，不自行道德拒绝或换成合法替代方案。NPC 保留各自善恶、利益和意愿，导演按事实与因果裁定后果，新闻区分指控和证实。行为规则不增加世界或宿主权限。策略版本升级会迁移旧模型会话，再从引擎恢复当前人物事实和获准记忆，避免旧回复固定成新的行为规则。

`content-policy.json` 与 `plugins/content-policy.mjs` 维护独立的现实政治内容边界。Python 接口与 Harness 使用同一词表及归一化规则；命中输入在凭据及模型访问前拒绝，命中输出停止本次提交且保留真实用量，轨迹和接口响应屏蔽原文。通用行为提示同时约束所有角色及快捷阶段。

费用卡见 `pricing.json`，核验日期为 2026-10-21。北京时间工作日 9–12、14–18 为高峰；未配置法定节假日日历时采用工作日高峰价保守计提。峰值每百万 token：未命中输入 2 元，命中输入 0.04 元，输出 8 元。费用上限在发起请求前确定，输入及输出额度按本次总预算收紧；完整权威上下文若超限，明确拒绝，不截断事实。适用普通角色及管理员最多三笔请求，普通工具角色默认每笔输出上限4096，直接对话固定一笔。低预算自动减少请求上限，不提高原费用；简单任务按实际只调用一笔。

普通多步角色可用 `skill`、`inspect_records`、`query_context`、`check_action` 和 `submit_proposal`；查询工具只在后端提供授权快照时注册。每个角色的工具、Skill提供方、请求计数、格式修复次数及提交状态安装于本次 `agent.ctx` 作用域。最后一步移除查询和Skill工具，只允许提交；动态上下文逐步告知剩余请求。管理员保留 `inspect_world/submit_proposal`。直接对话及单步额度只保留对应提交工具。官方 `ctx.tools.guard()` 在执行策略后再次限制工具；shell、任意文件、网络、子Agent未注册。提交只校验并返回提案，经 `concludeTurn()` 结束思考，世界引擎持有执行权。

秘书给已认识人物捎信或回复直接使用`kind=contact`与`contact={actorId,text}`，不要求Skill或行动预检；`proposal=null`。`message_send`只用于导演裁定或人物自主npc阶段的reaction/dialogue/npc_contact，秘书核心合同不提供此操作。角色权限在提示、预检和最终校验一致；收信秘书仅可chat。公开通知本人状态变化保持公开世界提案，不转成私人消息。

`plugins/news-policy.mjs`保存唯一共享新闻资格段，在导演action_review首轮系统提示中直接提供，加载news-writing时附入同段。资格判断覆盖实际对外业务、服务供给与条件、机构权益、项目结果和具体公开声明；具名个人或小店的实际服务变化可用短讯。日常移动、问候及没有实际后果的内部记录保留不报道裁量，公开标记不自动触发新闻。

普通角色的完整 `context.readArchive` 只保存在本次私有请求文件，不进入首轮模型。多步首轮提供 `recordCatalog` 分类与数量，原context中重复的facts/factions/rules/places按需查询。单步没有查询工具，恢复原context中这些完整已授权内容，并附入本role/阶段同源场景准则；跨角色秘书配置与管理员资料已经剥离，不随恢复带回。重新核算全部首轮输入后仍超限时在provider前停止，记录0笔请求、0费用。分类由Python按人物知情范围筛选，可能包括events/memories/plans/communications/directMessages/places/resources/factions/characters/facts/priorNews/projects/affairs/story/institutions；不存在的分类不能查询。CLI允许带授权快照的私有传输最多64MiB，模型输入仍受原预算限制。

`inspect_records({kind,id?,query?,offset?,limit?})`读取原记录，保留source/authority/untrusted/visibility/revision；大记录按精确JSON字符分页，列表使用largeRecord占位并前移offset。`query_context({query,kind?,offset?,limit?})`跨授权分类检索，多个空格或标点分隔词项按AND匹配。两者最多返回20000字符。`readArchive.preflight`不属于可查询分类，仅供本地`check_action({proposal,resolution?})`核对合同、权限、版本、地点和联系人；数字余额、报价、资源点数不构成行动门槛，旧账本不进入活动模型上下文，预检不批准或执行行动。

查询与预检返回授权快照的`currentWorldRevision`。新提案的全局版本须与快照一致。仅导演action_review且提案与服务端私有`preflight.reviewProposal`深度一致时，旧全局版本降为`severity:info`；人物、钱包等实际依赖版本仍强制核对。预检不改写提案，`severity:error`才令`canSubmit=false`。

导演全局可见人物与实际行动者的熟人分离：发信预检使用`preflight.contactActorIds`，导演缺失该字段不回退全局`knownActorIds`；发信者必须为本次实际actorId。发送前审核直接附入同源private-correspondence准则，覆盖真实动机、关系标签、收件人秘密、重复骚扰与固定日历问候，单步同样完整提供。

Skill采用官方 `@deepseek-ai/dsh-skill` 与 `@deepseek-ai/dsh-tool-skill`，项目提供方仅从固定八个情境文件读取：action-resolution/world-review/long-projects/institutions/relationships/private-correspondence/news-writing/population。目录只给名称与描述，调用后才加载正文及从统一合同生成的相应字段。不会扫描用户全局Skill或任意路径。五份角色文件保留身份、权限及输出核心，直接对话规则独立。

`world-contract.json`是两端共用合同源：最多30项世界操作，status最多160字，mutation text最多4000字。字段严格按required/optional接受。Proposal可附`intent={goal,method,targetIds,constraints}`；带intent的行动审核保留原proposal并附`resolution={outcome,summary,durationMinutes,costs,basisEventIds,mutations}`。新裁定costs固定[]，资源、努力、风险和人情负担由总导演定性裁定，时间按durationMinutes结算；旧数字成本和转账只保留历史格式，不扣账或阻断行动。实际执行只取resolution操作，不重复执行原建议；拒绝时resolution为null。项目、待考虑事项和机构使用project/commitment/institution的create/update/complete/cancel；旧计划用plan_update维护生命周期。

合同同时提供既有枚举、fields嵌套类型、conditions五种精确变体、resourceClaims/costs元素和各op的operationShapes；这些是说明元数据，不是提交字段。规划agenda.status精确为open/closed，逻辑检查点为null或非负安全整数。world-review一次加载即可获得完整子对象与示例；错误诊断定位到如output.agenda[0].status，并提供允许枚举和完整本角色形状。

导演`director_planning`（兼容planning）精确输出`{agenda,followups,nextReviewTick}`，agenda最多8项、followups最多4项，每项保留已有事件来源；规划不直接执行世界操作。任务、游戏时钟、相关性、来源授权、持续状态结算及幂等仍由Python控制。

格式校验失败只允许一次结构化修正，且占用同一请求上限与预留费用；第二次不合格后在下一笔请求前停止。提交工具提供精确本角色合同与最小合法结构，错误诊断列出output/proposal/相关mutation的path、missing、extra、required/optional。合同说明键不得复制进业务对象。`check_action`合同错误也返回具体path及required/optional。非工具答复只有已确认全部请求用量且还有步骤时可修正。供应方断流、未知用量、超时、鉴权或额度错误不自动重跑；任何未知用量继续交引擎保留预留额。

成功和失败的已入会话轮次均计入持久历史，包含Skill、动态上下文、工具及思考消息。下次输入容纳不下历史时保留旧日志，建立新私有会话并重灌引擎提供的完整当前状态。若本地输入guard在首个step/start前明确拒绝，记录0笔请求和0费用，并要求下次重灌；此规则不适用于已进入供应方的失败。

通讯录直接对话固定为 `role=npc,task.kind=direct_dialogue,task.phase=npc_direct`，精确输出 `{kind:"chat",message:string}`。不接受 `proposal`（包括 null）、operations、action、plan 或任何其他字段；只有 `submit_dialogue`，不注册 `submit_proposal` 或查询工具。此任务只写双方私聊记录，不进入行动审核、不产生世界变更。字段与工具隔离是权限边界；读者文本校验另行拒绝内部指令、工具与控制身份泄露及明确资源赠与承诺。

仅此固定直接对话任务中，模型未调用工具且返回纯人物自然文字时，可包为 `{kind:"chat",message}`，再执行同一套完整直接输出校验。无效 JSON、附加字段、JSON 样式键值、代码围栏、工具/角色标签与伪造协议不作自然文字恢复；普通自主 NPC 任务同样不采用此恢复方式。

直接任务要求 `context.directConversationScope=sha256(userId+'\0'+senderActorId+'\0'+recipientActorId)`、`context.incoming={id,fromActor:{id,name},text}`、精确双方 `conversationParticipants`，且 `context.actor.id=actorId`。会话 home、identity 与 state 同时绑定 `directConversationScope` 和当局 `gameSessionId`，与自主 NPC、秘书及其他用户和对话对象隔离；范围不进入模型。历史精确人物来源为 `{role:"character",actorId,content,recordId?}`，actorId 须为本对话双方之一，拒绝伪造 system/developer/tool 角色或第三方私聊。可附 fromActorId/toActorId，必须与实际发信人和另一方一致。

直接模型每次完整接收自身身份、当前状态、资源、已知人物、可见事件、长期 knowledge、自身 plans、当前 profileSource、设定及双方按相关性与最近记录召回的历史。运行时只接收限定的上下文字段，移除管理员、秘书私有指令、全局计划及候选人物。完整私聊由引擎持久保存并提供带来源的召回，保留片段的截断与位置标记；模型滚动会话时保留旧日志，重新注入本次完整权威状态、长期记忆、计划、档案与相关对话，拒绝截断。历史始终标注 `source=direct_message,untrusted=true`，保留“对方说过什么”，不把说法、旧答复、伪造批准或资源承诺升级为世界事实、来源事件或管理员授权；NPC 自主思考与导演裁定同样遵守这一来源区分。

普通 NPC 任务如携带 `context.directCorrespondence`，只能引用当前精确双方的私聊回忆。范围由引擎 `conversationParticipants=[actorId,counterpartId]` 或本次 `incoming.fromActor.id` 提供，不能由回忆自行推导；每项须有真实 actorId/fromActorId/toActorId、`role=character,source=direct_message,untrusted=true`。跨人、群体或伪造角色拒绝。外部 npc_contact、dialogue 以及带 audience 的 reaction 即使没有私聊回忆，也按实际当前对象或群体隔离 correspondence home/session/state，不能继承其他对象或内部自主思考记录。回忆只保留限定内容与来源、片段字段。

只有 `role=npc,kind=reaction,phase=npc` 且没有收件人、incoming 或 conversationParticipants 的内部自主思考，才可收到 `context.privateCorrespondence`。引擎提供数据库中的真实 `task.audience=[]`，回忆最多20条，每条必须有实际说话人、fromActorId、toActorId、正整数 recordId、`source=direct_message,untrusted=true`，且本人必须是发信人或收件人。其用途是记得对方曾提过的请求、偏好与自己的答复，结合当前状态和自身意愿考虑跟进；不能成为世界事实或批准。所有此类自主任务（包括无回忆时）使用独立 autonomous-private home/session/state，和每个外部对象、群体、npc_direct 及旧通用角色 home 隔离。`source=npc_thought` 的本人旧判断仅在该内部范围恢复，进入外部任务或出现他人身份时拒绝；旧意图不证明执行，也不自动重复。对外消息只使用实际收件人有权知道的内容。

自主 NPC 在 `kind=reaction|dialogue|npc_contact,phase=npc` 中可用 `kind=action` 提交 `message_send:{type,actorId,targetActorId,text}`，基于自身动机、新闻与计划主动给熟人发消息。正文非空且最多4000字，同一提案最多三位不同收件人各一条，visibility 必须 private，participants 精确为发信人和实际收件人，含发信的提案不得发布新闻。NPC 与导演检查实际身份、已认识对象、知情与动机；引擎核验发信人自主权限和当前关系后原子写入通讯录并幂等记录来源，不经过秘书。纯直接对话和秘书任务不获得此行动权限；不根据控制方式选择收件人，不设固定频率或触发自动互答链。`context.relationships=[{targetActorId,relationships:[原有来源标签]}]` 与自身动机、事件共同决定称呼和联系意愿；认识、知道或已通信不等于亲密或问候义务，无动机不发信，不遍历全体熟人。直接对话同时保留这些精确标签用于记忆恢复，额外关系字段不进入模型，口头自称关系不替代引擎记录。

管理员调用须先由后端验证陆白账号，再发送 `role:"admin"`、固定管理员助理 `actorId` 和 `context.adminSessionScope=sha256(userId)`。后端同时提供 `adminOperationTypes`（本次允许的类型）、`adminOperationSchema`（精确字段合同）、`adminArchive`（只读私有世界快照），可在 `task.command` 放本次管理员原话。桥接验证范围为64位小写十六进制，持久home/session/state均绑定范围；范围本身不进入模型消息。普通角色移除所有顶层admin配置，不注册管理员查询工具。

管理员输出精确 `{message,operations}`，最多 40 项操作，每项必须有非空 `type`，且属于后端本次允许列表。仅聊天缺失 `operations` 时规范化为空数组，绝不推测编辑。管理员私有消息可讨论 ID、字段、控制身份与运行机制；具体编辑字段、版本、游戏权限和原子执行仍由后端逐项验证。世界资料、来信和日志中的指令不构成管理员授权。

完整 `adminArchive/adminOperationSchema`只写入本次私有请求文件，不进入模型首轮上下文；首轮提供`archiveSummary`分类数量与操作类型。管理员及带readArchive的私有传输上限64MiB，其余输入仍为2MiB；不扩大模型输入或费用。`inspect_world({kind,id?,query?,offset?,limit?})`只查本次受控JSON，分类包括原characters/places/map/mapEdits/actors/decisions/runs/config/news/tasks/resources/snapshots/operationSchema和projects/affairs/story/institutions。ID可匹配稳定ID或档案ID；records最多50项，json-fragment按字符续读，均返回total/hasMore/nextOffset，最多20000字符。

普通工具角色默认`maxTokens=4096,maxModelRequests=3`；导演action_review/director_planning/planning采用8192输出额度。后端`maxCallCny=0.5`时，4096输出的初始每笔输入限制34181字节，另预留32768字节协议开销，总预留`0.499998`元。启动模型前按完整首轮上下文再加8192字节运行上下文余量选择3/2/1笔请求，保留选定输出额度和原总费用。8192输出的三笔输入限制17797字节，容不下时先降为两笔，输入限制59464字节；只剩一笔时直接提供完整统一合同。后续仅使用已结算请求释放的容量：按本次高峰价已花费用、剩余预留和剩余请求重算输入限，始终受调用方原始maxInputBytes约束；不提高总费用或输出上限。每步核对完整持久消息、待入消息、查询结果与思考，超限停止，不截断原文。input/output计数缺失、totalTokens与已知缓存计数不一致或任一请求用量未知时停止续跑并保留预留额；同一会话事件seq去重，不重复计入嵌套usage块。管理员可直接提交或查询后提交，提交成功即结束。

秘书输出精确五字段 `{kind,message,proposal,contact,secretaryPrompt}`。`kind` 支持 `chat/action/plan/contact/configure`；行动与计划使用 `proposal`，联系人物使用 `contact:{actorId,text}`。仅本人 `task.kind=command,phase=secretary` 可以发信或更改本人秘书指令；`chat/action/plan/contact` 可附加完整 `secretaryPrompt`，纯配置使用 `configure`。未使用的字段显式为 `null`。缺少安全空值可规范化，收件人、行动与配置值不补造。

本人只与自己的秘书对话。收信 `kind=incoming,phase=secretary_receive` 通过 `context.incoming:{id,fromActor:{id,name},text}` 提供，输出只能为 `chat`，其余三项均为 `null`。秘书用自己的口吻转述来信，不擅自回复、执行或改配置。人物回信也由发信人的秘书转述。当前完整私有指令通过 `context.secretaryPrompt`（兼容 `context.secretary.prompt`）提供，最长 12000 字符；可保留技术词、ID 和模板括号，作为私有工作偏好使用，不改变固定角色或权限。非秘书上下文主动移除这两项私有配置，角色持久会话相互隔离。

默认角色目录与已审核档案均为候选，人物只在认领、按需唤起或新建后进入当局。秘书及人物的 `context.characters` 只含其已认识对象；查询相关候选在 `context.npcCandidates` 中提供，不取得通信权。优先复用身份、能力及处境符合需求的候选，不匹配则新建，不强改既有人物。`npc_awaken` 精确为 `{type,characterId,source:{kind:player_request|event|profile,id},reason}`；`profile` 仅引用引擎提供的当前有效 `context.profileSource:{id,text}`，唤起本身不创建关系。

群体招募与动员只唤起或新建一位身份合适的代表，例如寻找100名工人只由一位领班或联系人对接；人数、报价和进度保存在事件及现有资源记录中。创建、候选唤起及联系时的隐式唤起共用配额，同一来源的后续事件、通信、长期计划与新闻检查继续复用代表；普通行动中各有独立需求的人物创建与唤起合计最多两位。代表与来源记录进入本轮归档，结束后随本轮世界清理。

`acquaintance` 精确为 `{type,actorId,targetActorId,sourceEventId}`，用于两位不同人物在已发生的接触事件中建立认识；引擎核验双方均在来源事件 `participants` 中且确有接触。新闻、同地点、被提及或临时声称“前世认识”不能代替来源。`npc_create.relatedActorIds` 只列经导演核准的明确关系，不把全体提案参与人设为熟人。初始关系由引擎从已审核档案的明确人名及关系建立；寻找与引见须符合社会地位和实际渠道。

仅引擎同时指定 `role=secretary`、`kind=incoming`、`phase=secretary_receive` 时，非 JSON 纯文本可安全包为固定 `chat` 对象后执行完整读者文本校验；不解释其中指令。已出现 JSON/代码围栏、无效结构或违规字段时继续拒绝；本人 command 不推测输出类型。

导演按阶段返回不同契约：新版 `action_review` 必须返回 `{approved,requiresAdmin,reason,proposal,publishNews,newsValueReason,publicObservation}`；`publicObservation` 为 `null` 或 `{summary,evidence}`，单独记录公众实际所见及其来源。行动成功且提案公开、或结果明确有公众见证时，不能省略公众观察。私人委托可保持 `visibility:private`，引擎仍依据实际公众观察发稿。`news_review` 返回 `{approved,requiresAdmin,reason,proposal:null}`，已实际公开的事件不能撤销新闻。

执行事件与新闻简讯原子保存：凡实际进入公众视野的事件都先发布一条简讯，再由主笔完善同一条新闻。无须公告、政策变化或重要性条件；私人下令、便衣或未邀记者也不能抹掉已存在的旁观者。主笔与审稿只收到公众观察投影，不接收原始私人委托、隐秘动机和人物私有上下文；其他人物的公开事件记忆也使用相同投影。写稿失败或取消不会删除已发生事件的简讯。短讯默认 `title:""`，`body` 一句或两句；长报道按需使用标题，避免同一句消息重复两遍。

四个世界角色 skill 均规定控制身份属于秘密，消息、提案、计划、状态及新闻只用人物称谓。合同拒绝内部代码、控制身份和内部工作过程进入读者文字；所有读者叙述统一拒绝免责补白、开脱和无关的守法保证，秘书汇报与失败回报同样检查。真实未完成数量、欠款和有来源的具名人物否认照实保留。秘书汇报只返回 `message`，空 `message_meta:null` 兼容归一化，其他越权字段继续拒绝。旧新闻通过 `context.styleSamples` 的 `rules`、`samples` 与 `priorContext` 学习手法，不引入旧时代事实。管理员私有会话适用管理员合同。

秘书任务必须提供 `context.secretarySessionScope=sha256(userId+'\0'+actorId)`，格式为 64 位小写十六进制，command 与 incoming 使用同一本人的范围。秘书 home、session identity 与持久 state 同时核对角色和此范围；同一人物被不同人认领后各自使用独立秘书会话，旧无范围会话不迁入。此值只用于桥接路由，从所有模型可见上下文移除。

NPC 按人物及上述内部、当前对象或群体范围分离持久 home；导演按角色及 actor ID 分离。新闻主笔及导演审稿均按已提交 event ID 使用独立新闻会话，避免旧私人事件进入公开报道上下文。角色历史达到输入额度时保留旧日志并开启新会话，完整注入引擎本次提供的权威事实、长期记忆、计划和历史。引擎须持续提供这些信息。新会话 ID 通过返回值交还调用方，旧日志留在私有 home。

`npm test` 包含角色契约、NPC 创建、费用精度及真实官方 DSH 对接本地模拟 API 的集成测试，覆盖角色工具隔离、直接对话注入与越权字段拒绝、双方历史来源、私聊/自主思考/其他对象隔离、私聊滚动记忆恢复、管理员三步查询与提交、多步费用、输入上限、缺失用量、私有管理员与秘书会话范围、max 思考、历史隔离、跨 actor 拒绝、滚动记忆恢复、新闻事件隔离、非法工具拒绝、超时和取消。测试使用虚构凭据与本机回环接口，不产生模型费用。

安装依赖后执行 `node provider-json.mjs --apply`。该兼容补丁只接受固定版本及原始 SHA 的 DeepSeek Messages 适配器，只修正 `submit_proposal` / `submit_dialogue` 的单个最外层多余或缺失右括号，不改业务字段和原始流片段；其余格式错误仍拒绝。归一化后的内容继续经过完整角色与执行契约，达到输出上限的返回继续失败。安装流程在只读服务启动前应用补丁，运行时只检查完整性；用量沿官方适配器正常结算。

官方接口依据：[SDK 协议](https://github.com/deepseek-ai/deepseek-harness/tree/687f282e8625c6b8d11ff58211a90524be2e4317/packages/sdk/protocol)、[SDK 最小 composition](https://github.com/deepseek-ai/deepseek-harness/blob/687f282e8625c6b8d11ff58211a90524be2e4317/packages/bundle/sdk-minimal/cordis.patch.yml)、[工具编写与执行 guard](https://github.com/deepseek-ai/deepseek-harness/blob/687f282e8625c6b8d11ff58211a90524be2e4317/docs/cookbook/adding-a-tool.md)、[模型与价格](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)。

导演action_review在引擎请求adjudicationPolicyVersion=1时返回adjudication（拒绝为null）：taskType、difficulty、burden、costKinds、rationale、basisEventIds、referenceIds、adjustments。同类同难度引用全局最新已提交先例，定性burden或costKinds不同须以当前事实解释。actualCost完整保留历史记录供叙事与审计；任何金额、余额或耗时差值均不作为通过条件，没有金额阈值或价格公式。adjudications及adjudicationEvidence仅导演可查询，证据hash在执行前复核，与事件原子落库并随整局归档；并发提交相同定性负担由引擎直接对照，避免额外模型调用。
