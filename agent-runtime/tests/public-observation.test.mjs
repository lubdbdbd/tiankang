import test from 'node:test';
import assert from 'node:assert/strict';
import {validateOutput,outputContract,hasPublicScene} from '../contracts.mjs';

const proposal={summary:'市长安排一次走访。',visibility:'private',participants:['tkc-mayor'],relatedActorIds:[],expectedRevision:0,mutations:[],requiresAdmin:false};
const task={phase:'action_review',proposal,publicObservationVersion:1};
const output={approved:true,requiresAdmin:false,reason:'走访已实际完成。',proposal,publishNews:false,newsValueReason:'私下下令。',publicObservation:{summary:'市长走访街巷，与市民当面交谈。',evidence:'市民及旁边住户实际看见走访。'}};

test('adjudication requires a separate public observation and retains the private commission',()=>{
  assert.ok(outputContract('director',task).required.includes('publicObservation'));
  assert.equal(validateOutput('director',structuredClone(output),task).publicObservation.summary,output.publicObservation.summary);
  const missing={...output};delete missing.publicObservation;assert.throws(()=>validateOutput('director',missing,task));
  assert.equal(task.proposal.visibility,'private');
});
test('eyewitness facts cannot be hidden by private intent or lack of announcement',()=>{
  for(const summary of ['警员在众人眼下带走两名成年人。','街坊聚拢堵住巷口。','与二十余名市民当面交谈。']){
    assert.ok(hasPublicScene(summary));const p={...proposal,summary};
    assert.throws(()=>validateOutput('director',{...output,proposal:p,publicObservation:null},{...task,proposal:p}));
  }
  for(const summary of ['密室会面无人目睹。','避免围观，双方私下交谈。','如果当众执行会招来议论。'])assert.equal(hasPublicScene(summary),false);
});
test('a public event cannot be cancelled in the newsroom',()=>{
  assert.throws(()=>validateOutput('director',{approved:false,requiresAdmin:false,reason:'没有公告所以取消。',proposal:null,newsDisposition:'cancel'},
    {phase:'news_review',newsReviewVersion:1,event:{newsRequired:true}}));
});
test('secretary reports reject protective padding while preserving real incomplete results',()=>{
  for(const message of ['医官未参与威逼。','市府款项一分未支。','此次并非违法行为。','走访没有动用公款。'])
    assert.throws(()=>validateOutput('secretary',{message},{phase:'secretary_report'}));
  assert.doesNotThrow(()=>validateOutput('secretary',{message:'只找到四人，还差六人，尚未付款。'},{phase:'secretary_report'}));
  const message='警长声称：“我未参与威逼。”';
  assert.doesNotThrow(()=>validateOutput('secretary',{message},{phase:'secretary_report',result:{summary:message}}));
});

test('an empty report metadata placeholder does not discard the actual report',()=>{
  assert.deepEqual(validateOutput('secretary',{message:'周成已被带回警署。',message_meta:null},{phase:'secretary_report'}),
    {message:'周成已被带回警署。'});
  assert.throws(()=>validateOutput('secretary',{message:'周成已被带回警署。',message_meta:{approved:true}},{phase:'secretary_report'}));
});

test('institutional excuses are allowed but narrator hedging tails are rejected',()=>{
  const event={id:'event-public',summary:'警务小队强行带走周成。市政府声称只是例行处置。',visibility:'public',participants:['tkc-mayor']};
  const news={title:'',body:event.summary,eventId:event.id,visibility:'public',participants:event.participants};
  assert.doesNotThrow(()=>validateOutput('news',news,{event}));
  for(const body of ['警务小队强行带走周成。市府对外只称例行处置，未说明周成所涉事由。',
    event.summary+'不能证明此次处置违法。',event.summary+'尚不能确认存在滥权。']){
    assert.throws(()=>validateOutput('news',{...news,body},{event:{...event,summary:body}}));
    assert.throws(()=>validateOutput('secretary',{message:body},{phase:'secretary_report',result:{summary:body}}));
  }
  const body='令人震惊的是，警察竟然没有任何理由就带走了一位商贩。';
  assert.doesNotThrow(()=>validateOutput('news',{...news,body},{event:{...event,summary:body}}));
  const quote='警长声称：“不能证明是我动的手。”';
  assert.doesNotThrow(()=>validateOutput('news',{...news,body:quote},{event:{...event,summary:quote}}));
});
