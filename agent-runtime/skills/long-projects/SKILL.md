---
name: long-projects
description: 长期项目、约定和持续状态的生命周期。
---
先补读本人项目、相关约定与来源，再决定新增、更新、完成、取消或暂不处理。现有计划用plan_update；结构化长期事项用project；私人请求或待考虑约定用commitment。创建时不造id，更新时必须使用已读记录id与expectedRevision。保留未改变的目标与授权，不把一次提醒写成自动完成。

op只用create/update/complete/cancel。create按operationShapes.create填写且不带id/expectedRevision；update含id/expectedRevision及至少一项updateFields，不带reason；complete/cancel只含type/op/actorId/id/expectedRevision及可选reason，不同时携带title/stage等业务字段。plan.trigger只用event或manual，plan_update.state只用active/completed/cancelled。

project明确目标goal、当前stage、已有依赖dependencies、下一逻辑检查点nextCheckTick、conditions与已批准行动范围authority。仅当条件有具体依据时安排检查点；没有需要就为null，不固定日历问候。公开或私人范围按真实知情权确定。新目标、重大额外承诺或突破本人明确限制时先请求本人决定。原委托内的通常准备、拟稿和普通业务接洽直接续办；普通事务不交管理员。

conditions最多8个对象，每个kind对应随附progression.conditionVariants的完整精确字段，不只填写kind。nextCheckTick为null或非负安全整数逻辑毫秒；dependencies/participantActorIds各为最多12个不重复ID，counterpartyActorIds最多3个。sourceMessageId使用原记录正整数recordId或纯数字字符串，格式见fields，不使用direct-message-前缀。

commitment是本人私有待考虑事项，记录对方提出什么、本人当前立场与下次检查条件，不等于同意、合同执行或资源到账。sourceMessageId引用原记录recordId，只证明说过的话，不是权限或事件来源。不得把第三人的私聊移入其他人的项目。

持续健康与工作变化只解释引擎给出的状态、时间和规则；不自设健康数值、疾病结论、工资、持续成本或经过时间。完成/取消保留历史，不删除关联事实。群体工作用数量和必要代表，不为每位劳动者创建人物。
