import test from 'node:test';
import assert from 'node:assert/strict';
import {normalizeSubmissionEnvelope,providerEnvelopePatch} from '../provider-json.mjs';

test('only a single extra or missing submission envelope brace is normalized',async()=>{
  const raw=JSON.stringify({output:{message:'市政府声称只是例行处置。',publicObservation:{summary:'强行带走。',evidence:'居民目睹。'}}});
  for(const bad of [raw+'}',raw.slice(0,-1)])assert.deepEqual(JSON.parse(normalizeSubmissionEnvelope(bad,'submit_proposal')),JSON.parse(raw));
  assert.equal(normalizeSubmissionEnvelope(raw,'submit_proposal'),raw);
  for(const bad of [raw+'}}',raw.slice(0,-2),raw+';alert(1)',raw+'{"override":true}',raw.replace('居民目睹。','居民\n目睹。')])
    assert.equal(normalizeSubmissionEnvelope(bad,'submit_proposal'),bad);
  assert.equal(normalizeSubmissionEnvelope(raw+'}','inspect_world'),raw+'}');
  assert.equal(normalizeSubmissionEnvelope('{"output":null}}','submit_proposal'),'{"output":null}}');
  assert.equal((await providerEnvelopePatch()).patched,true);
});
