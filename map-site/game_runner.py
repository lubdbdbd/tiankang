"""Private, bounded subprocess bridge to the project's DeepSeek Harness plugin."""

import json
import os
from pathlib import Path
import shutil
import subprocess


def resolve_runtime_directory(runtime_root=None, site_root=None):
    """Resolve both the local checkout and the release-scoped deployed runtime."""
    site = Path(site_root or Path(__file__).resolve().parent).resolve()
    runtime = Path(runtime_root or os.environ.get('TK_GAME_RUNTIME', str(site.parent / 'agent-runtime'))).resolve()
    release_runtime = runtime / site.parent.name
    if not (runtime / 'cli.mjs').is_file() and (release_runtime / 'cli.mjs').is_file():
        runtime = release_runtime
    return runtime


class ModelRunError(RuntimeError):
    def __init__(self, message, usage=None, model=None, code=None, trace=None, validation_error=None):
        super().__init__(message)
        self.usage = usage
        self.model = model
        self.code = code
        self.trace = trace
        self.validation_error = validation_error


def contract_validation_error(result):
    """Keep a contract failure available to private repairs, not player prose."""
    error = result.get('error')
    if not isinstance(error, dict) or error.get('code') != 'INVALID_OUTPUT':
        return None
    trace = result.get('trace')
    if not isinstance(trace, dict) or not isinstance(trace.get('events'), list):
        return None
    prefix = 'Error: TIANKANG_INVALID_OUTPUT:'
    for event in reversed(trace['events']):
        if not isinstance(event, dict) or event.get('type') != 'tool/result':
            continue
        for block in event.get('data', {}).get('message', {}).get('content', []):
            content = block.get('text', '') if isinstance(block, dict) else ''
            if not isinstance(content, str) or not content.startswith(prefix):
                continue
            try:
                diagnostic = json.loads(content[len(prefix):])
            except ValueError:
                continue
            if isinstance(diagnostic, dict) and isinstance(diagnostic.get('message'), str):
                return diagnostic['message'][:1500]
    return None


class DshRunner:
    def __init__(self, runtime_root=None, secret_file=None, state_root=None, timeout=150):
        root = Path(__file__).resolve().parent
        self.runtime = resolve_runtime_directory(runtime_root, root)
        self.secret_file = Path(secret_file or os.environ.get('TK_GAME_SECRET_FILE', str(Path.home() / '.codex' / 'secrets' / 'tiankang-agent.json'))).resolve()
        self.state_root = Path(state_root or os.environ.get('TK_GAME_STATE', str(root / '.accounts' / 'dsh'))).resolve()
        self.timeout = timeout
        self.node = os.environ.get('TK_GAME_NODE') or shutil.which('node')

    def available(self):
        return bool(self.node and (self.runtime / 'cli.mjs').is_file()
                    and (self.secret_file.is_file() or os.environ.get('DEEPSEEK_API_KEY')))

    def __call__(self, role, actor_id, task, context, history):
        if not self.available():
            raise ModelRunError('模型运行配置尚未就绪。',
                                {'costCny': 0, 'inputTokens': 0, 'outputTokens': 0}, code='NOT_CONFIGURED')
        self.state_root.mkdir(parents=True, exist_ok=True)
        complete_review = role == 'director' and task.get('phase') == 'action_review' and task.get('actionFeedbackVersion') == 1
        call_timeout = 300 if complete_review and self.timeout == 150 else self.timeout
        request = {'role': role, 'actorId': actor_id, 'task': task, 'context': context,
                   'history': history, 'config': {
                   'privateHomeRoot': str(self.state_root), 'timeoutMs': (call_timeout - 10) * 1000,
                   'maxTokens': (16384 if task.get('phase') == 'action_review' and task.get('actionFeedbackVersion') == 1
                                 and task.get('kind') not in ('reaction', 'dialogue', 'npc_contact') else 8192)
                   if role == 'director' and task.get('phase') in ('action_review', 'director_planning', 'planning') else 4096}}
        if task.get('phase') in ('npc_consult', 'secretary_report'):
            request['config']['maxModelRequests'] = 1
        if role == 'admin':
            request['config']['maxModelRequests'] = 3
        if isinstance(context.get('budget'), dict):
            request['config']['maxCallCny'] = context['budget'].get('maxCostCny', 0.5)
        if self.secret_file.is_file():
            request['config']['secretFile'] = str(self.secret_file)
        process = subprocess.Popen([self.node, str(self.runtime / 'cli.mjs')],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   cwd=str(self.runtime), env={key: value for key, value in os.environ.items()
                                       if not key.startswith('TIANKANG_ARK_') and key not in ('ARK_API_KEY', 'ARK_BASE_URL')})
        try:
            stdout, stderr = process.communicate(json.dumps(request, ensure_ascii=False).encode('utf-8'), timeout=call_timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            raise ModelRunError('模型处理超时，任务已保留。', code='TIMEOUT') from None
        try:
            result = json.loads(stdout.decode('utf-8-sig'))
        except (ValueError, UnicodeError):
            raise ModelRunError('模型返回格式无效，任务已保留。') from None
        if not isinstance(result, dict):
            raise ModelRunError('模型返回格式无效，任务已保留。')
        if process.returncode or 'error' in result:
            # Provider or subprocess errors can contain credentials or private context.
            error = result.get('error')
            code = error.get('code', '') if isinstance(error, dict) else ''
            messages = {'AUTH_FAILED': '模型认证失败，请管理员检查接口配置。',
                        'INSUFFICIENT_BALANCE': '模型服务余额不足，请管理员处理。',
                        'TIMEOUT': '模型处理超时，任务已保留。'}
            raise ModelRunError(messages.get(code, '模型处理失败，任务已保留。'),
                                result.get('usage'), result.get('model'), code, result.get('trace'),
                                contract_validation_error(result))
        if not isinstance(result.get('output'), dict) or not isinstance(result.get('usage'), dict):
            raise ModelRunError('模型返回格式无效，任务已保留。', result.get('usage'), result.get('model'))
        return result
