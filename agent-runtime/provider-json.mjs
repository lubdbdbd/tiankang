import {createHash} from 'node:crypto';
import {readFile,writeFile} from 'node:fs/promises';
import {fileURLToPath} from 'node:url';
import path from 'node:path';

// Only one outer submission brace can change; inner data stays untouched.
export function normalizeSubmissionEnvelope(raw,name) {
  if(!['submit_proposal','submit_dialogue'].includes(name)||typeof raw!=='string')return raw;
  try{JSON.parse(raw);return raw;}catch{}
  for(const candidate of [raw.replace(/\}\s*$/u,''),raw+'}']){
    try{
      const value=JSON.parse(candidate);
      if(value&&typeof value==='object'&&!Array.isArray(value)&&Object.keys(value).length===1&&
        Object.hasOwn(value,'output')&&value.output&&typeof value.output==='object'&&!Array.isArray(value.output))return candidate;
    }catch{}
  }
  return raw;
}
const ROOT=path.dirname(fileURLToPath(import.meta.url));
const UPSTREAM='eba35025ed1eedda89c51f2da46a3a968f7be1d59719f2ceeadfc4518dff37d6';
const MARKER='// TIANKANG_SUBMISSION_ENVELOPE_V1\n';
const ORIGINAL='if (block.content.type === "tool-call" && block.json.length > 0) block.content.arguments = block.json;';
const REPLACEMENT='if (block.content.type === "tool-call" && block.json.length > 0) block.content.arguments = tiankangSubmissionEnvelope(block.json, block.content.name);';
const helper=MARKER+normalizeSubmissionEnvelope.toString().replace('normalizeSubmissionEnvelope','tiankangSubmissionEnvelope')+'\n';
const digest=text=>createHash('sha256').update(text).digest('hex');
export async function providerEnvelopePatch(apply=false) {
  const directory=path.join(ROOT,'node_modules/@deepseek-ai/dsh-llm-deepseek');
  const info=JSON.parse(await readFile(path.join(directory,'package.json'),'utf8'));
  if(info.version!=='0.2.1-rc.2')throw Error('Unexpected DeepSeek transport version');
  const file=path.join(directory,'lib/index.js');const source=await readFile(file,'utf8');
  if(source.startsWith(helper)&&source.includes(REPLACEMENT)){
    if(digest(source.slice(helper.length).replace(REPLACEMENT,ORIGINAL))!==UPSTREAM)throw Error('DeepSeek transport patch integrity mismatch');
    return {patched:true,version:info.version};
  }
  if(digest(source)!==UPSTREAM||source.split(ORIGINAL).length!==2)throw Error('Unexpected DeepSeek transport source');
  if(!apply)throw Error('DeepSeek submission envelope compatibility patch is missing');
  await writeFile(file,helper+source.replace(ORIGINAL,REPLACEMENT));
  return {patched:true,version:info.version};
}
if(process.argv[1]&&path.resolve(process.argv[1])===fileURLToPath(import.meta.url))console.log(JSON.stringify(await providerEnvelopePatch(process.argv.includes('--apply'))));
