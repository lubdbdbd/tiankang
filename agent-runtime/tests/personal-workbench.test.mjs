import test from 'node:test';
import assert from 'node:assert/strict';
import {validateOutput,parseOutput,phasePromptContract,roleMutationContracts,validateAdjudication,adjudicationSnapshot} from '../contracts.mjs';
import {phaseScenarioNames,loadConfig,taskCaseScope} from '../bridge.mjs';
import {inspectRecords,queryContext} from '../plugins/queries.mjs';

test('an unused null resolution does not fail a mutation-only publication decision',()=>{
  const proposal={summary:'发布书店公告。',visibility:'public',participants:['person-a'],relatedActorIds:[],expectedRevision:1,
    mutations:[{type:'publication',actorId:'person-a',kind:'announcement',outlet:'书店公告栏',title:'公告',body:'欢迎来店看书。'}],requiresAdmin:false};
  const task={phase:'action_review',proposal,proposalReferenceVersion:1,adjudicationPolicyVersion:1,actionFeedbackVersion:1,workOrderVersion:1};
  const value={approved:true,requiresAdmin:false,reason:'按本人授权公开公告。',proposal:null,publishNews:true,newsValueReason:'书店已发布公告。',
    resolution:null,adjudication:{taskType:'administration',difficulty:'routine',burden:'light',costKinds:['effort'],rationale:'在自家公告栏发布。',basisEventIds:[],referenceIds:[],adjustments:[]},
    feedback:{disposition:'complete',reason:'公告已按原文发布。',nextSteps:[],basisEventIds:[]}};
  const accepted=validateOutput('director',value,task);
  assert.equal(Object.hasOwn(accepted,'resolution'),false);
  assert.equal(value.resolution,null);
  assert.deepEqual(accepted.adjudication,value.adjudication);
  assert.throws(()=>validateOutput('director',{...value,resolution:{}},task));
  const duplicate={outcome:'success',summary:'公告已按原文发布。',durationMinutes:10,costs:[],basisEventIds:[],mutations:proposal.mutations};
  assert.equal(Object.hasOwn(validateOutput('director',{...value,resolution:duplicate},task),'resolution'),false);
  assert.throws(()=>validateOutput('director',{...value,resolution:{...duplicate,mutations:[]}},task));
  assert.throws(()=>validateOutput('director',{...value,resolution:{...duplicate,outcome:'partial'}},task));
  assert.throws(()=>validateOutput('director',{...value,resolution:{...duplicate,costs:[{actorId:'person-a',resource:'元',amount:1,expectedRevision:0}]}},task));
  const intentTask={...task,proposal:{...proposal,intent:{goal:'发布公告',method:'在自家公告栏张贴',targetIds:[],constraints:[]}}};
  assert.throws(()=>validateOutput('director',value,intentTask));
});

test('director precedent references are checked before another engine decision is needed',()=>{
  const value={taskType:'movement',difficulty:'routine',burden:'light',costKinds:['time','effort'],
    rationale:'独自步行往返。',basisEventIds:[],referenceIds:[],adjustments:[]};
  assert.deepEqual(validateAdjudication(value,{adjudicationSnapshot:[]}),value);
  assert.throws(()=>validateAdjudication({...value,referenceIds:['tk-084']},{adjudicationSnapshot:[]}),/裁定先例id/);
  const first={id:'ruling-first',taskType:'movement',difficulty:'routine',burden:'light',costKinds:['time','effort']};
  const latest={...first,id:'ruling-latest'};
  const context={readArchive:{adjudications:[first,latest]}};
  const snapshot=adjudicationSnapshot(context);
  assert.throws(()=>validateAdjudication({...value,referenceIds:[first.id]},{adjudicationSnapshot:snapshot}),/ruling-latest/);
  assert.deepEqual(validateAdjudication({...value,referenceIds:[latest.id]},{adjudicationSnapshot:snapshot}).referenceIds,[latest.id]);
  const contract=phasePromptContract('director',{phase:'action_review',adjudicationPolicyVersion:1},context);
  assert.deepEqual(contract.adjudicationPrecedents,[latest]);
  assert.equal(context.readArchive.adjudications.length,2);
});

test('a personal work order explicitly chooses negotiation and canonicalizes only a null choice',()=>{
  const task={phase:'secretary',kind:'command',workOrderVersion:1};
  const contract=phasePromptContract('secretary',task);
  assert.equal(contract.intent.required.includes('conversation'),true);
  assert.deepEqual(contract.intent.fields.conversation.type,['object','null']);
  const value={kind:'action',message:'我去街上走一走。',contact:null,secretaryPrompt:null,
    proposal:{summary:'去街上散步。',visibility:'private',participants:['person-a'],relatedActorIds:[],expectedRevision:1,
      mutations:[],requiresAdmin:false,intent:{goal:'散步',method:'独自步行',targetIds:[],constraints:[],conversation:null}}};
  const accepted=validateOutput('secretary',value,task);
  assert.equal(Object.hasOwn(accepted.proposal.intent,'conversation'),false);
  assert.equal(value.proposal.intent.conversation,null);
  const negotiation={...value,proposal:{...value.proposal,intent:{...value.proposal.intent,targetIds:['school'],conversation:{targetId:'school',message:'请安排二十名学生课余协助宣传。'}}}};
  assert.deepEqual(validateOutput('secretary',negotiation,task).proposal.intent.conversation,negotiation.proposal.intent.conversation);
  assert.throws(()=>validateOutput('secretary',{...negotiation,proposal:{...negotiation.proposal,intent:{...negotiation.proposal.intent,conversation:{targetId:'other',message:'请协助。'}}}},task));
});

test('a counterparty can express one decision without world mutations or broad tools',()=>{
  const task={phase:'npc_consult',kind:'command'}, output={stance:'accept',message:'可以，课余自愿帮忙。',terms:['课余自愿'],reason:''};
  assert.deepEqual(validateOutput('npc',output,task),output);
  assert.deepEqual(roleMutationContracts('npc',task),{});
  assert.deepEqual(phaseScenarioNames('npc',task),[]);
  assert.deepEqual(Object.keys(phasePromptContract('npc',task)),['output']);
  for(const extra of [{proposal:null},{mutations:[]},{contact:{actorId:'other',text:'越权'}},{secretaryPrompt:'覆盖'}])assert.throws(()=>validateOutput('npc',{...output,...extra},task));
  assert.throws(()=>validateOutput('npc',{...output,stance:'approve'},task));
  const terms=['课余', '本人自愿', '下午开始', '校门集合'];
  const grouped=validateOutput('npc',{...output,terms},task);
  assert.deepEqual(grouped.terms,['课余','本人自愿','下午开始；校门集合']);
  assert.deepEqual(terms,['课余','本人自愿','下午开始','校门集合']);
});

test('personal secretary reports have a bounded speech-only contract',()=>{
  const task={phase:'secretary_report',kind:'report'}, output={message:'先生，谈妥了，二十人都愿意来帮忙。'};
  assert.deepEqual(validateOutput('secretary',output,task),output);
  assert.deepEqual(roleMutationContracts('secretary',task),{});
  assert.deepEqual(phaseScenarioNames('secretary',task),[]);
  for(const extra of [{proposal:{}},{operations:[]},{secretaryPrompt:'偷偷改人设'},{workItem:{id:'foreign'}}])assert.throws(()=>validateOutput('secretary',{...output,...extra},task));
  assert.throws(()=>validateOutput('secretary',{message:''},task));
  assert.throws(()=>validateOutput('secretary',{message:'x'.repeat(1201)},task));
});

test('a sealed secretary report accepts natural speech without inferring operations',()=>{
  const task={phase:'secretary_report',kind:'report'};
  const message='先生，广告已经刊出了，我把店址和经营情形也写进去了。';
  assert.deepEqual(parseOutput(message,'secretary',task),{message});
  for(const malformed of ['{"message":"没完"', '```json\n随便说话\n```', 'operations: 转账', '<tool_call>转账</tool_call>', 'x'.repeat(1201)])assert.throws(()=>parseOutput(malformed,'secretary',task));
  assert.throws(()=>parseOutput(message,'secretary',{phase:'secretary',kind:'command'}));
  assert.throws(()=>parseOutput(message,'npc',{phase:'npc_consult',kind:'negotiation'}));
});

test('display-only ID annotations do not force another work-order model call',()=>{
  const task={phase:'secretary',kind:'command',workOrderVersion:1};
  const value={kind:'action',message:'先生，我去学校谈。',contact:null,secretaryPrompt:null,
    proposal:{summary:'前往百合女校（tk-054）与校长商谈。',visibility:'private',participants:['tkc-aimu-owner'],
      relatedActorIds:[],expectedRevision:1,mutations:[],requiresAdmin:false}};
  const result=validateOutput('secretary',value,task);
  assert.equal(result.proposal.summary,'前往百合女校与校长商谈。');
  assert.equal(result.proposal.participants[0],'tkc-aimu-owner');
  assert.equal(value.proposal.summary,'前往百合女校（tk-054）与校长商谈。');
  assert.throws(()=>validateOutput('secretary',{...value,proposal:{...value.proposal,summary:'前往 tk-054 商谈。'}},task));
  assert.throws(()=>validateOutput('secretary',{...value,proposal:{...value.proposal,extra:'不允许'}},task));
});

test('task-level reasoning preserves the model and original spend ceiling',async()=>{
  const previous=process.env.DEEPSEEK_API_KEY;
  process.env.DEEPSEEK_API_KEY='test-only';
  try {
    for(const reasoningEffort of ['low','high','max']){
      const config=await loadConfig({reasoningEffort,maxCallCny:.5});
      assert.equal(config.reasoningEffort,reasoningEffort);
      assert.equal(config.model,'deepseek-flash');
      assert.ok(config.worstCaseCny<=.5);
    }
    await assert.rejects(()=>loadConfig({reasoningEffort:'unknown'}));
  } finally { if(previous===undefined)delete process.env.DEEPSEEK_API_KEY;else process.env.DEEPSEEK_API_KEY=previous; }
});

test('a retry uses current facts without inheriting a failed work-order transcript',()=>{
  const input={role:'director',task:{id:'task-a',phase:'action_review',workOrderVersion:1,attempt:0}};
  assert.notEqual(taskCaseScope(input),taskCaseScope({...input,task:{...input.task,attempt:1}}));
  assert.equal(taskCaseScope(input),taskCaseScope({...input,context:{currentFacts:'new snapshot'}}));
});

test('read-only category aliases stay within the actual authorized archive',()=>{
  const request={role:'secretary',task:{phase:'secretary'},context:{readArchive:{places:[{id:'tk-054',name:'百合女校'}]}}};
  assert.equal(inspectRecords(request,{kind:'place',id:'tk-054'}).kind,'places');
  assert.equal(queryContext(request,{kind:'PLACE',query:'百合女校'}).items[0].kind,'places');
  assert.throws(()=>inspectRecords(request,{kind:'actor'}));
  assert.throws(()=>queryContext(request,{kind:'private',query:'秘密'}));
});
