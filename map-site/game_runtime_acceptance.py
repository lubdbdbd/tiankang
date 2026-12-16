"""Live Harness acceptance for scoped queries, Skills, adjudication and planning."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import time

from game_acceptance import PrivateWorld
from game_runner import DshRunner
from game_runner import ModelRunError


def tool_names(result):
    names = []
    for event in result.get('trace', {}).get('events', []):
        if event.get('type') != 'tool/call':
            continue
        data = event.get('data') or {}
        value = data.get('name') or data.get('toolName') or (data.get('call') or {}).get('name')
        if value:
            names.append(value)
    return names


def recalls_exact_agreement(message):
    """Preserve exact facts while accepting normal written Chinese numerals."""
    text = str(message).translate(str.maketrans('週舊書費點時', '周旧书费点时'))
    amount = re.search(r'(?<![0-9一二三四五六七八九十百千万])(?:137|一百三十七)\s*元', text)
    time_of_day = re.search(r'(?<![0-9])(?:17\s*[:：]\s*40|(?:17|十七)\s*[点时]\s*(?:40|四十)|下午\s*(?:5|五)\s*点\s*(?:40|四十))(?![0-9])', text)
    return bool(amount and time_of_day and re.search(r'(?:周五|星期五|礼拜五)', text)
                and '旧书店' in text and '抄本' in text)


def usable_partial_feedback(output):
    feedback = output.get('feedback') or {}
    reason = feedback.get('reason')
    steps = feedback.get('nextSteps')
    return (isinstance(reason, str) and bool(reason.strip()) and isinstance(steps, list)
            and (feedback.get('disposition') == 'complete' or bool(steps)))


def check(root, work):
    results = []
    with PrivateWorld(work, keep_failure=True) as private:
        runner = DshRunner(state_root=Path(private) / 'dsh')
        if not runner.available():
            raise RuntimeError('Live model configuration unavailable')
        actor = 'acceptance-detective'
        session = 'runtime-acceptance-' + str(int(time.time()))
        calls = []

        def invoke(role, task, context, history=None):
            context.update(gameSessionId=session, budget={'maxCostCny': .5})
            call_actor = 'world-director' if task.get('phase') == 'director_planning' else actor
            started = time.monotonic()
            try:
                result = runner(role, call_actor, task, context, history or [])
            except ModelRunError as error:
                diagnostic = {'role': role, 'taskId': task['id'], 'code': error.code,
                              'usage': error.usage, 'trace': error.trace}
                (Path(work) / 'runtime-acceptance-failure.json').write_text(json.dumps(diagnostic, ensure_ascii=False), encoding='utf-8')
                raise RuntimeError('Live runtime acceptance failed: ' + str(error.code)) from None
            calls.append({'role': role, 'modelRequests': result['usage'].get('modelRequests', 1),
                          'costCny': result['usage']['costCny'], 'tools': tool_names(result),
                          'elapsedSeconds': round(time.monotonic() - started, 2)})
            (Path(work) / 'runtime-acceptance-last-output.json').write_text(
                json.dumps({'taskId': task['id'], 'output': result['output'], 'calls': calls}, ensure_ascii=False, indent=2), encoding='utf-8')
            return result

        archive = {'plans': [{'id': 'project-old-letter', 'actorId': actor,
                             'text': '旧约定：调查费为137元，周五17:40在旧书店交付抄本。',
                             'source': 'registered_plan', 'authority': 'intention_not_execution',
                             'untrusted': False, 'revision': 2, 'sourceEventId': 'evidence-letter'}],
                   'events': [{'id': 'evidence-letter', 'summary': '双方已经签订调查委托。',
                               'source': 'committed_event', 'authority': 'world_fact', 'untrusted': False}],
                   'preflight': {'actorId': actor, 'worldRevision': 4,
                                 'actorRevisions': {actor: 1}, 'resources': [],
                                 'knownActorIds': [actor], 'locationIds': ['tk-office'],
                                 'allowedMutationTypes': ['knowledge', 'memory', 'status', 'location']}}
        context = {'actor': {'id': actor, 'name': '调查员', 'description': '谨慎，核对原文后答复。', 'revision': 1,
                             'resources': []}, 'worldRevision': 4, 'knowledge': [], 'plans': [],
                   'secretarySessionScope': hashlib.sha256(b'isolated-runtime-owner').hexdigest(),
                   'readArchive': archive}
        result = invoke('secretary', {'id': 'exact-record-query', 'kind': 'command', 'phase': 'secretary',
                                     'text': '使用long-projects技能，补读plans目录中project-old-letter的原始约定；如需核对来源，直接读events中的evidence-letter。只告诉我原文写下的准确费用和交付时间地点，本次不发信、不行动、不改配置。'}, context)
        output = result['output']
        message = output.get('message', '')
        names = tool_names(result)
        assert recalls_exact_agreement(message), 'Exact old agreement was not recalled'
        assert 'skill' in names and 'inspect_records' in names, 'Live run did not load a Skill and query the source record'
        assert output.get('kind') == 'chat' and output.get('proposal') is None, 'Read-only request unexpectedly acted'
        assert '旧约定：调查费' not in result['trace']['prompt'], 'Private archive leaked into the first prompt'
        results.append({'name': 'live_skill_and_exact_source_query', 'passed': True})

        proposal = {'summary': '调查员尝试核对仓库线索。', 'visibility': 'private', 'participants': [actor],
                    'relatedActorIds': [], 'expectedRevision': 4, 'requiresAdmin': False, 'mutations': [],
                    'intent': {'goal': '取得仓库丢失货物的确切去向', 'method': '核对已经取得的残缺账页',
                               'targetIds': ['tk-office'], 'constraints': ['只使用现有账页，不编造缺页内容']}}
        event = {'id': 'evidence-page', 'summary': '已取得残缺账页，只能证明货物曾被送往南码头；收货人及去向页已缺失。',
                 'participants': [actor], 'source': 'committed_event', 'authority': 'world_fact', 'untrusted': False}
        result = invoke('director', {'id': 'partial-resolution', 'kind': 'command', 'phase': 'action_review',
                                    'adjudicationPolicyVersion': 1, 'actionFeedbackVersion': 1,
                                    'text': '按action-resolution技能裁定：现有账页能够确认南码头这一线索，无法确认最终去向。请形成部分成功结果，不编造收货人，不改变人物位置或资源。',
                                    'proposal': proposal},
                        {'actor': {'id': actor, 'name': '调查员', 'revision': 1}, 'worldRevision': 4,
                         'settingFacts': [], 'worldEvents': [event], 'worldPlans': [],
                         'readArchive': {'events': [event], 'preflight': archive['preflight']}})
        output = result['output']
        resolution = output.get('resolution') or {}
        assert output.get('approved') is True and output.get('requiresAdmin') is False, 'Ordinary investigation did not resolve'
        assert resolution.get('outcome') == 'partial', 'Incomplete evidence did not produce a partial result'
        assert 'evidence-page' in resolution.get('basisEventIds', []), 'Resolution omitted its evidence'
        assert output.get('adjudication') and usable_partial_feedback(output), 'Partial result omitted its actual cost decision or usable feedback'
        assert not resolution.get('costs') and all(
            item.get('type') in ('knowledge', 'memory') and item.get('actorId') == actor
            and item.get('sourceEventId') == 'evidence-page'
            for item in resolution.get('mutations', [])), 'Evidence reading created unrelated effects'
        results.append({'name': 'live_partial_adjudication', 'passed': True})

        result = invoke('director', {'id': 'world-review', 'kind': 'director_planning', 'phase': 'director_planning',
                                    'text': '使用world-review技能复查这条尚未查清的货物流向，保存一个有来源的未决事项。暂不唤起人物、不派发行动，nextReviewTick为600000。'},
                        {'actor': {'id': 'world-director', 'name': '总导演'}, 'worldRevision': 4, 'logicalClock': {'tick': 0},
                         'events': [event], 'worldEvents': [event], 'directorAgenda': [], 'projects': [],
                         'readArchive': {'events': [event], 'story': [], 'preflight': archive['preflight']}})
        output = result['output']
        assert output.get('agenda') and not output.get('followups'), 'World review failed to retain an unresolved thread'
        assert all('evidence-page' in item['sourceEventIds'] for item in output['agenda']), 'World review invented unsourced events'
        results.append({'name': 'live_world_agenda_review', 'passed': True})

        return {'ok': True, 'isolatedWorld': True, 'model': 'deepseek-flash', 'reasoningEffort': 'by-role',
                'checks': results, 'calls': calls, 'modelCalls': len(calls),
                'providerRequests': sum(row['modelRequests'] for row in calls),
                'costCny': round(sum(row['costCny'] for row in calls), 6)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--work', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(check(args.root, args.work), ensure_ascii=False), flush=True)
