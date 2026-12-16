#!/usr/bin/env node
import { runAgent, checkRuntime } from './bridge.mjs';
import { BridgeError } from './contracts.mjs';

const controller = new AbortController();
process.once('SIGTERM', () => controller.abort());
process.once('SIGINT', () => controller.abort());
let size = 0; const chunks = [];
try {
  if (process.argv.includes('--check')) {
    process.stdout.write(`${JSON.stringify(await checkRuntime())}\n`);
    process.exit(0);
  }
  for await (const chunk of process.stdin) {
    size += chunk.length;
    if (size > 64 * 1024 * 1024) throw new BridgeError('INVALID_INPUT', '私有归档输入超过 64 MiB');
    chunks.push(chunk);
  }
  let input;
  try { input = JSON.parse(Buffer.concat(chunks).toString('utf8')); }
  catch { throw new BridgeError('INVALID_INPUT', 'stdin 必须为唯一 JSON 对象'); }
  if (input?.role !== 'admin' && !input?.context?.readArchive && size > 2 * 1024 * 1024) throw new BridgeError('INVALID_INPUT', '输入超过 2 MiB');
  const result = await runAgent(input, { signal: controller.signal });
  process.stdout.write(`${JSON.stringify(result)}\n`);
} catch (error) {
  const safe = error instanceof BridgeError ? error : new BridgeError('RUNTIME_FAILURE', '角色运行失败');
  process.stdout.write(`${JSON.stringify({ error: { code: safe.code, message: safe.message }, ...(safe.usage ? { usage: safe.usage } : {}), ...(safe.sessionId ? { sessionId: safe.sessionId } : {}), ...(safe.model ? { model: safe.model } : {}), ...(safe.trace ? { trace: safe.trace } : {}) })}\n`);
  process.exitCode = 1;
}
