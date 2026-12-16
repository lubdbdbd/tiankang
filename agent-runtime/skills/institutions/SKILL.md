---
name: institutions
description: 机构职权、代表、人数和资源声明核对。
---
先补读机构台账和来源事件，核对发起者的职权、代表身份、人数与资源声明。institution是持久台账。新resourceClaims固定[]，资源条件按已定档事实和导演难度裁定作定性说明，不创建数字余额、资源点数或预算门槛。代表离场不清空机构。

resourceClaims是最多30个精确{actorId:string,resource:string,amount:有限非负number}对象；memberCount是0至1000000000的整数，representativeActorIds是最多8个不重复人物ID。op只用create/update/complete/cancel，逐项按随附operationShapes确定该操作的必需/可选字段；complete/cancel仅关闭基础字段和可选reason，不附更新内容。

创建/更新核对已定档身份、既有来源和实际职权，由导演裁定普通业务能否成立。模型不添加admin_approved等授权字段，不用人物自称代替权限，不因数字资料缺失自动升级管理员。创建不造id，更新使用原id和expectedRevision。complete/cancel关闭事项并保留历史，不删除机构过去发生的事实。无需逐人唤起工人、居民或士兵；复用有具体身份与路径的必要代表。
