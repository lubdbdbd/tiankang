import test from 'node:test';
import assert from 'node:assert/strict';
import {validateOutput,outputContract,fieldContractDifferences,outputRepairDiagnostic} from '../contracts.mjs';
const proposal={summary:'人物在甲地公开走访。',visibility:'public',participants:['actor-a'],relatedActorIds:[],expectedRevision:0,mutations:[],requiresAdmin:false};
const task={phase:'action_review',proposal,publicObservationVersion:1,newsMapVersion:1};
const output={approved:true,requiresAdmin:false,reason:'实际走访已完成。',proposal,publishNews:true,newsValueReason:'市民已在场看到走访。',publicObservation:{summary:'人物在甲地与市民当面交谈。',evidence:'甲地市民实际看见。',map:{placeIds:['tk-001'],chain:{title:'街巷走访','state':'ongoing',previousEventIds:['event-1']},impact:{level:'normal',reason:''}}}};
test('new cartography contract requires explicit annotations and retains causal references',()=>{
  assert.deepEqual(validateOutput('director',structuredClone(output),task).publicObservation.map,output.publicObservation.map);
  const missing=structuredClone(output);delete missing.publicObservation.map;
  assert.throws(()=>validateOutput('director',missing,task));
});
test('major influence needs its public result and a chain can explicitly end',()=>{
  const value=structuredClone(output);value.publicObservation.map.chain.state='ended';value.publicObservation.map.impact={level:'major',reason:'道路停用已改变附近运输线路。'};
  assert.doesNotThrow(()=>validateOutput('director',value,task));value.publicObservation.map.impact.reason='';assert.throws(()=>validateOutput('director',value,task));
});
test('the supplied observation schema describes nested map fields and finds missing annotations',()=>{
  const schema=outputContract('director',task).fields.publicObservation;
  assert.deepEqual(fieldContractDifferences(output.publicObservation,schema,'publicObservation'),[]);
  const missing=structuredClone(output.publicObservation);delete missing.map;
  assert.ok(fieldContractDifferences(missing,schema,'publicObservation').length);
  const malformed=structuredClone(output.publicObservation);malformed.map.chain.state='pending';
  assert.ok(fieldContractDifferences(malformed,schema,'publicObservation').length);
  assert.deepEqual(fieldContractDifferences(null,schema,'publicObservation'),[]);
  assert.deepEqual(fieldContractDifferences(missing,outputContract('director',{...task,newsMapVersion:undefined}).fields.publicObservation,'publicObservation'),[]);
});
test('narration repair preserves actual obstacles and calls for a direct result',()=>{
  const repair=outputRepairDiagnostic('director',output,task,new Error('resolution summary 包含叙述者免责补白'));
  assert.match(repair.instruction,/实际数量/);
  assert.match(repair.instruction,/目标阻碍/);
  assert.match(repair.instruction,/保留原提案/);
});
