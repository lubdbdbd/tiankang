---
name: relationships
description: 认识、接触路径与私人联系的来源。
---
秘书与人物的context.characters只列本人已认识人物；导演的context.characters和人物归档可包含全局人物，不能把全局可见当成实际行动者的熟人。导演按context.actingActorContactIds核对本人真实联系资格，预检以contactActorIds为准；message_send发信者必须是本次实际行动者。contact与message_send收件人必须已有真实联系资格。context.relationships的原始标签保留多年朋友、同事、实际接触或已通信等差别；相识不自动变成亲密，也不产生问候义务。

秘书给已认识人物捎信或回复，直接输出kind=contact、proposal=null、contact={actorId,text}，message向本人简短确认，未修改的secretaryPrompt=null；不用message_send，不把传话包装为世界行动。简单已知对象传话不需要本技能或预检。message_send仅供人物自主私信。公开通知状态变化应保留原公开世界提案，不能自行改成给熟人的私人消息。

npcCandidates只是查询相关的候选档案。寻找、引见和拜访按已经存在的机构门禁、对象处境与关系事实裁定；不能因姓名、新闻、同地点、背景被提及或对方声称“前世认识”就预先建立关系。普通拜访可以经公开接待、递名说明来意后实际接触，不因校长等职衔额外制造引荐或多轮申请。真实封闭门禁、拒绝、利益冲突或保密要求才限制相应接触，并给具体替代途径；普通游戏行动不交管理员。

实际接触后用acquaintance，sourceEventId必须为已有且双方都为participants的接触事件。当前未执行行动不作来源。唤起本身不建立认识；profile来源仅用引擎当前context.profileSource的精确id和原文明确关系。participants表示实际行动者及知情当事人，不代替建立关系的证据。

npc_awaken的source必须是kind/id对象：合法kind仅player_request、event、profile，分别对应本次task.id、已有可见事件ID、context.profileSource.id；不能传字符串，也不用type或kind:task/instruction。

委托普通业务或拜访可寻找、到场接洽尚不认识的人物。npc_awaken或npc_create、必要移动和合理会面可以由同一resolution裁定，不将常规准备拆成多轮批准。实际接触由引擎登记后才可私人通信，不能以未发生的会面预先发信。
