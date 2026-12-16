export const CHAT_URL='https://chatgpt.com/c/00000000-0000-4000-8000-000000000000';
export const GAME_ORIGIN='http://127.0.0.1:8787';
export const LOCAL_ORIGIN='http://127.0.0.1:8769';
export const PREFIX='/api/game/admin/image-browser';
export const MAX_IMAGE_BYTES=8*1024*1024;
export function gameOrigin(value) {
  const url=new URL(value);
  if(![GAME_ORIGIN,LOCAL_ORIGIN].includes(url.origin)) throw Error('仅支持天康站点和本地验收地址。');
  if(url.username||url.password||url.pathname!=='/'||url.search||url.hash) throw Error('站点地址无效。');
  return url.origin;
}
export function validJob(job) {
  return job && /^portrait-[a-f0-9]{32}$/.test(job.id) && typeof job.prompt==='string' && job.prompt.length<20000
    && job.prompt.includes('任务编号：'+job.id) && /^[a-f0-9]{32}$/.test(job.lease)
    && job.chatUrl===CHAT_URL && /^[a-f0-9]{64}$/.test(job.sourceHash);
}
export function messageKey(job){ return 'portrait-message-'+job.id.slice(9)+'-'+job.sourceHash.slice(0,16); }
export function binding(job,clientId){return {clientId,chatUrl:CHAT_URL,jobId:job.id,lease:job.lease};}
