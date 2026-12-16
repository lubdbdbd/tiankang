import { readFile } from 'node:fs/promises';
import { WORLD_CONTRACT, outputContract } from '../contracts.mjs';
import { NEWS_ELIGIBILITY_POLICY } from './news-policy.mjs';

export const SCENARIO_SKILLS = Object.freeze({
  'action-resolution': { description: '调查、移动、交易或持续工作的意图、成本、部分成功与结果裁定。', roles: ['director', 'secretary', 'npc'] },
  'world-review': { description: '总导演复查跨事件因果、悬而未决的故事和各方后续动机，提交规划。', roles: ['director'] },
  'long-projects': { description: '建立、更新、完成或取消长期项目与待考虑事项，核对阶段、依赖和触发条件。', roles: ['director', 'secretary', 'npc'] },
  institutions: { description: '核对机构代表、人数、资源声明与职权来源，维护机构台账。', roles: ['director', 'secretary', 'npc'] },
  relationships: { description: '寻找人物、建立实际接触与认识、联系已认识人物时核对路径和来源。', roles: ['director', 'secretary', 'npc'] },
  'private-correspondence': { description: '人物主动私信与私聊回忆的动机、收件人范围和秘密边界。', roles: ['director', 'npc'] },
  'news-writing': { description: '选择值得报道的公共变化，按旧稿手法写新闻并复查事实来源。', roles: ['director', 'news'] },
  population: { description: '按需唤起或创建人物，群体只引入必要代表并复用已有档案。', roles: ['director', 'secretary', 'npc'] },
});

export function registerScenarioProvider(ctx, request) {
  const supplied = new Set(Array.isArray(request.preloadedSkills) ? request.preloadedSkills : []);
  const entries = Object.entries(SCENARIO_SKILLS).filter(([name, definition]) => definition.roles.includes(request.role) && !supplied.has(name));
  const candidates = entries.map(([name, definition]) => ({ name, source: 'tiankang-controlled', provider: 'tiankang-scenarios', description: definition.description, rank: 250, locator: name, invocation: { modelInvocable: true, userInvocable: false } }));
  return ctx.skills.registerProvider(() => ({
    name: 'tiankang-scenarios',
    async list() { return candidates; },
    async get(candidate, options) {
      options.signal?.throwIfAborted();
      if (!candidates.some(value => value.name === candidate.name && value.locator === candidate.locator)) return undefined;
      const content = await readFile(new URL(`../skills/${candidate.locator}/SKILL.md`, import.meta.url), { encoding: 'utf8', signal: options.signal });
      const types = {
        'action-resolution': ['resource_transfer', 'location', 'status', 'knowledge', 'memory', 'plan'],
        'long-projects': ['project', 'commitment', 'plan', 'plan_update'], institutions: ['institution'], relationships: ['acquaintance', 'npc_awaken'],
        'private-correspondence': ['message_send'], population: ['npc_create', 'npc_awaken'],
      }[candidate.name] ?? [];
      const task = request.task ?? {};
      const contract = { version: WORLD_CONTRACT.version, limits: WORLD_CONTRACT.limits, ...(types.length ? { mutations: Object.fromEntries(types.map(type => [type, WORLD_CONTRACT.mutations[type]])) } : {}), ...(candidate.name === 'action-resolution' ? { intent: WORLD_CONTRACT.intent, resolution: WORLD_CONTRACT.resolution, ...(request.role === 'director' && task.adjudicationPolicyVersion === 1 ? { adjudication: WORLD_CONTRACT.adjudication } : {}), ...(request.role === 'director' && task.actionFeedbackVersion === 1 ? { actionFeedback: WORLD_CONTRACT.actionFeedback } : {}) } : {}), ...(candidate.name === 'world-review' ? { planning: WORLD_CONTRACT.planning } : {}), ...(['long-projects', 'institutions'].includes(candidate.name) ? { progression: WORLD_CONTRACT.progression } : {}) };
      return { name: candidate.name, source: candidate.source, description: candidate.description, provider: 'tiankang-scenarios', invocation: candidate.invocation, content: content.replace(/^---\r?\n[\s\S]*?\r?\n---\r?\n/, '') + (candidate.name === 'news-writing' ? '\n共享新闻资格准则：\n' + NEWS_ELIGIBILITY_POLICY + '\n' : '') + '\n本次统一精确合同（required列出的字段必需，optional列出的可省略，其余业务键禁止；required/optional/fields/enum/variants/operationShapes/limits均为合同说明，绝不复制成提案或操作的实际字段）：\n' + JSON.stringify(contract) + '\n本次输出字段以此阶段合同为准，未启用的版本字段不得输出：\n' + JSON.stringify(outputContract(request.role, task, true)) };
    },
  }));
}
