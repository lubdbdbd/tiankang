import test from 'node:test';
import assert from 'node:assert/strict';
import {validateOutput,phasePromptContract,roleMutationContracts} from '../contracts.mjs';
import {phaseModelPolicy,phaseScenarioNames} from '../bridge.mjs';
import {recruitmentPrompt} from '../plugins/recruitment.mjs';

test('recruitment generation is one isolated bounded submission',()=>{
  const task={phase:'candidate_generate',kind:'recruitment_generation'};
  const output={name:'陶子文',description:'二十三岁学生，家境清寒，擅长记录。',title:'学生',background:'在城中求学。',skills:['抄写'],aspiration:'想挣学费。'};
  assert.deepEqual(validateOutput('director',output,task),output);
  assert.deepEqual(Object.keys(phasePromptContract('director',task)),['output']);
  assert.deepEqual(roleMutationContracts('director',task),{});assert.deepEqual(phaseScenarioNames('director',task),[]);
  assert.equal(phaseModelPolicy('director',task).maxTokens,4096);
  assert.throws(()=>validateOutput('director',{...output,proposal:{}},task));
  assert.throws(()=>validateOutput('director',{...output,skills:[]},task));
  assert.deepEqual(validateOutput('director',{...output,description_hidden_note:'',aspiration_placeholder:null},task),output);
  assert.deepEqual(validateOutput('director',{...output,id:''},task),output);
  assert.throws(()=>validateOutput('director',{...output,id:'invented-id'},task));
  assert.match(recruitmentPrompt(task),/高级酒吧/);
});
test('recruitment review requires exact evidence ids without world operations',()=>{
  const task={phase:'recruitment_review',kind:'recruitment_review'},no={accepted:false,reason:'尚在商谈',invitationMessageId:null,acceptanceMessageId:null};
  assert.deepEqual(validateOutput('director',no,task),no);
  assert.throws(()=>validateOutput('director',{...no,invitationMessageId:1},task));
  assert.throws(()=>validateOutput('director',{...no,accepted:true},task));
  assert.throws(()=>validateOutput('director',{...no,accepted:true,invitationMessageId:1,acceptanceMessageId:'2'},task));
  assert.throws(()=>validateOutput('director',{...no,mutations:[]},task));
  assert.equal(phaseModelPolicy('director',task).maxTokens,2048);
  assert.match(recruitmentPrompt(task),/引用/);assert.match(recruitmentPrompt(task),/currentReplyId/);
});
