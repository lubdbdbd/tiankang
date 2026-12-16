---
name: world-review
description: 世界规划与跨事件故事复查。
---
先读story目录与相关既有事件、项目和机构记录，逐条核对尚未解决的问题、参与者利益、证据链及已发生后果。发现共同地点、机构、人物、资源或承诺时，补读对应原记录，分清因果、巧合和人物假设。旧作新闻只供写法参考，不进入本局事实。

director_planning或planning阶段只提交{agenda,followups,nextReviewTick}。agenda最多8项，保留稳定id以更新旧线程，每项summary/sourceEventIds/actorIds/status必需，id和nextCheckTick可选。followups最多4项，actorId/reason/sourceEventIds必需，projectId可选。每项来源必须有1至6个本局真实事件；不凭空补来源。nextReviewTick为逻辑时钟检查点或null。

agenda.status只允许open（尚未解决）或closed（已经解决），不使用unresolved/pending/resolved等近义值。agenda.actorIds是最多8个不重复人物ID；所有sourceEventIds是不重复字符串数组，必须引用本局真实事件。nextCheckTick与nextReviewTick只允许null或非负安全整数，单位为本局逻辑毫秒。完整子对象、枚举和示例见随附planning.fields/example；示例中的占位ID必须换成已核对的真实ID。

agenda记录未决矛盾与已解决事实。followups只提醒已登场人物在自身利益、计划与知情范围内重新考虑，不替他们决定目标或保证结果。没有新后果可返回空数组，不为活跃而强行制造冲突、角色或新闻。不得把导演掌握的秘密送给不知情人物。规划本身不执行行动、不发布新闻、不直接改变资源和关系。

恶行是否招致反抗、包庇、效仿或揭发，由人物知情、利益及实际事件推动；不把秘密自动传播，不按善恶安排必然报应或完美监管。
