// One rule for action adjudication, news writing and news review.
export const NEWS_ELIGIBILITY_POLICY = `凡已经在公众视野中发生的事件，必须进入新闻；不另设重要性、机构规模、金额或公共后果门槛。市长公开走访、街头视察、当众带走人员、邻居围观或拦阻、公开交易与日常活动都适用，事实少就写一两句简讯。
公开性依据实际现场与知情范围：是否有市民、住户、街坊、顾客或其他旁观者实际看见。私下下令、便装行动、未通知官署、未发公告、没有记者、没有政策决定，都不等于现场无人看见。禁止把已经发生在街巷、公共院落、商圈等处且有人在场的事件仅因私人目的改判为秘密。真正隐蔽、仅参与者知情的信件内容、密谈、内宅事务与未实施计划仍保密，不编造目击者或自动曝光。
task.publicObservationVersion=1时，action_review必须给出publicObservation：公众可见的实际结果用{summary:"一两句可直接见报的已发生事实",evidence:"现场哪些人实际看见了什么"}；完全没有公开现场事实时为null。只写外界实际可见的动作、言论、结果与身份，不带入私人指令、秘密动机、信件正文、私人记忆或后台资料。原提案visibility表示委托知情范围，不决定实际行动的公开性。summary先给结果，避免冗长行程；人物与数量忠实保留。原提案已为public时须给出公开事实。已获准的publicObservation由引擎强制派发新闻，publishNews不得以“没有独立新闻价值”否决它。
已公开落实的业务、供给、机构职权、项目、冲突与公开声明同样报道，不能缩成内部字段变化。广告与公告实际发表用publication保存具名outlet、title、body，并publishNews=true；完整原文必须送达，不把拟稿、递交、受理或排期冒充发表。未发表的普通安排按原目标一并办理，不虚构逐次审批。
新闻只写本次task.event提供的已提交公开事实。引擎会在行动提交时先送出简讯，后续稿件完善同一事件，不重复发一条，也不影响行动与秘书汇报。私人发信内容不发布；拒绝且未实施的计划不发布。执行了但失败或仅部分成功的公开尝试仍报道实际发生的部分。
news_review只在publish/rewrite/cancel中选择：publish表示合格通过；rewrite须指出具体事实或写法问题；cancel仅用于确无可公开事实且未发表的旧事件。task.event.newsRequired=true或存在publication时不得cancel，也不能因日常、私人动机、无公告或已经有简讯撤回新闻。requiresAdmin=false、proposal=null；不重做原行动。`;
