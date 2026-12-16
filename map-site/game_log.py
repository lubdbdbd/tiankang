"""Small round records: narrative text, state changes and one final map."""
import base64
import copy
from datetime import datetime, timezone, timedelta
import hashlib
from html import unescape
from html.parser import HTMLParser
import json
import re


GAME_TABLES = {
    'actors', 'resources', 'players', 'secretaries', 'acquaintances',
    'messages', 'communications', 'direct_messages', 'events', 'news',
    'tasks', 'player_tasks', 'memories', 'plans', 'binding_history', 'secretary_prompt_history',
    'game_clock', 'game_projects', 'game_commitments', 'game_institutions',
    'game_director_agenda', 'game_director_followup_audit', 'game_wakeups', 'game_clock_advances',
    'game_adjudications', 'admin_audit', 'admin_news_versions', 'npc_portrait_jobs',
    'npc_portrait_calls', 'model_calls', 'metadata', 'recruitment_slots', 'recruitment_candidates',
}
# Only changes with story or character meaning belong in the journal. Append-only
# conversations/news already have their own rows; deleted rows are recovered below.
JOURNAL_TABLES = GAME_TABLES - {'model_calls', 'npc_portrait_calls', 'npc_portrait_jobs', 'metadata', 'game_clock', 'player_tasks'}
ACCOUNT_TABLES = {
    'characters', 'character_profiles', 'character_profile_history',
    'character_profile_titles', 'character_profile_title_history',
    'character_profile_reviews', 'character_canonical_profiles',
}
TEXT_FIELDS = {
    'text', 'body', 'title', 'name', 'description', 'status', 'observed_status',
    'summary', 'message', 'reason', 'news_value_reason', 'error', 'source',
    'note', 'rationale', 'objective', 'prompt',
}
LABELS = {'secretary': '秘书', 'director': '总导演', 'npc': '人物', 'faction': '势力',
          'news': '新闻', 'admin': '管理员 Agent', 'player': '玩家', 'user': '玩家',
          'interpret': '秘书', 'execute': '执行', 'review': '总导演', 'done': '回复'}


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def parsed(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (ValueError, TypeError):
            pass
    return value


class _HTMLText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style'):
            self.skip += 1
        if tag in ('br', 'p', 'div', 'li', 'tr', 'h1', 'h2', 'h3', 'h4'):
            self.parts.append('\n')

    def handle_endtag(self, tag):
        if tag in ('script', 'style'):
            self.skip = max(0, self.skip - 1)
        if tag in ('p', 'div', 'li', 'tr', 'h1', 'h2', 'h3', 'h4'):
            self.parts.append('\n')

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def text(value):
    """Remove presentation markup without dropping prose or limiting its length."""
    if not isinstance(value, str):
        return value
    value = value.replace('\r\n', '\n').replace('\r', '\n')
    if re.search(r'</?(?:p|div|br|span|strong|em|h[1-6]|ul|ol|li|table|tr|td|script|style)\b', value, re.I):
        parser = _HTMLText()
        parser.feed(value)
        value = ''.join(parser.parts)
    value = re.sub(r'!\[([^\]]*)\]\([^\n)]*\)', r'\1', value)
    value = re.sub(r'\[([^\]]+)\]\([^\n)]*\)', r'\1', value)
    value = re.sub(r'^\s*```[^\n]*\n?|^\s*```\s*$', '', value, flags=re.M)
    value = re.sub(r'^\s{0,3}(?:#{1,6}\s+|>\s?|[-*+]\s+)', '', value, flags=re.M)
    value = re.sub(r'^\s*([-*_])(?:\s*\1){2,}\s*$', '', value, flags=re.M)
    value = re.sub(r'(\*\*|__)(.+?)\1', r'\2', value, flags=re.S)
    value = re.sub(r'(?<!\w)([*_])([^\n]+?)\1(?!\w)', r'\2', value)
    value = re.sub(r'`([^`\n]+)`', r'\1', value)
    value = unescape(value)
    return re.sub(r'\n[ \t]*\n(?:[ \t]*\n)+', '\n\n', value).strip()


def narrative(value):
    value = parsed(value)
    if isinstance(value, str):
        return text(value)
    if isinstance(value, list):
        return '\n'.join(filter(None, (narrative(item) for item in value)))
    if not isinstance(value, dict):
        return ''
    # Protocol, tool envelopes and repeated context are not conversations.
    parts = []
    for key in ('title', 'summary', 'text', 'body', 'message', 'reply', 'reason', 'rationale', 'newsValueReason', 'error'):
        item = value.get(key)
        if isinstance(item, str):
            item = text(item)
            if item and item not in parts:
                parts.append(item)
    if not parts:
        for key in ('agenda', 'followups', 'proposal', 'adjudication', 'assessment', 'memories', 'plans'):
            item = narrative(value.get(key))
            if item and item not in parts:
                parts.append(item)
    return '\n'.join(parts)


def compact_archive(original, save_asset):
    if original.get('schemaVersion') == 2:
        return original
    archive = copy.deepcopy(original)
    sid = archive['session']['id']

    def clean(value, field=''):
        if isinstance(value, dict):
            if value.get('encoding') in ('base64', 'hex') and set(value) == {'encoding', 'data'}:
                raw = base64.b64decode(value['data'], validate=True) if value['encoding'] == 'base64' else bytes.fromhex(value['data'])
                digest = hashlib.sha256(raw).hexdigest()
                save_asset(digest, raw)
                return {'asset': digest, 'url': f'/api/game/replays/{sid}/assets/{digest}'}
            return {key: clean(item, key) for key, item in value.items()}
        if isinstance(value, list):
            return [clean(item, field) for item in value]
        if isinstance(value, str) and field in TEXT_FIELDS:
            return text(value)
        return value

    source = archive['source']['game']
    initial = archive.get('initialState', {})
    participating = {row['id'] for row in source.get('actors', []) + initial.get('game', {}).get('actors', []) if row.get('active', 1)}
    for table in ('players', 'tasks', 'messages', 'communications', 'direct_messages', 'events', 'game_adjudications'):
        for row in source.get(table, []):
            participating.update(row[key] for key in ('actor_id', 'sender_actor_id', 'recipient_actor_id') if row.get(key))
            participants = parsed(row.get('participants'))
            if isinstance(participants, list):
                participating.update(participants)
    for change in archive.get('changes', {}).get('game', []):
        if change['source_table'] == 'actors':
            for row in (change.get('before_row'), change.get('after_row')):
                row = parsed(row)
                if row:
                    participating.add(row['id'])
    source['actors'] = [row for row in source.get('actors', []) if row['id'] in participating]
    for table in ('actors', 'resources', 'npc_portrait_jobs'):
        if table in initial.get('game', {}):
            initial['game'][table] = [row for row in initial['game'][table] if row.get('actor_id', row.get('id')) in participating]
    for table in ('resources', 'npc_portrait_jobs'):
        source[table] = [row for row in source.get(table, []) if row.get('actor_id') in participating]
    # Deleted dialogue/news still belongs to the round. SQL journals are used
    # only to recover missing content, never copied as model/tool history.
    for table in ('news', 'messages', 'communications', 'direct_messages'):
        identity = 'seq' if table == 'news' else 'id'
        known = {row.get(identity) for row in source.get(table, [])}
        recovered = {}
        for change in archive.get('changes', {}).get('game', []):
            if change['source_table'] == table:
                for row in (change.get('before_row'), change.get('after_row')):
                    row = parsed(row)
                    if row and row.get(identity) not in known:
                        recovered[row[identity]] = dict(row, deleted=True)
        source.setdefault(table, []).extend(recovered.values())
    inputs = {item['id']: parsed(item['payload']) for item in source.get('model_call_inputs', [])}
    calls = []
    for row in source.get('model_calls', []):
        item = {key: row.get(key) for key in ('id', 'task_id', 'phase', 'state', 'model', 'cost', 'reserved', 'created_at', 'error', 'usage') if row.get(key) is not None}
        request = inputs.get(row['id'], {})
        item['role'] = request.get('role', row.get('phase')) if isinstance(request, dict) else row.get('phase')
        item['output'] = dump({'text': narrative(row.get('output'))})
        calls.append(clean(item))
    final_world = max(source.get('world_versions', []), key=lambda row: row['revision'], default=None)
    if not final_world:
        final_world = archive.get('initialState', {}).get('world')
    world = clean(parsed(final_world['snapshot'])) if final_world else {}
    map_fields = {'id', 'title', 'width', 'height', 'sourceSha256'}
    place_fields = {'id', 'name', 'number', 'kind', 'status', 'parentId', 'region', 'section',
                    'description', 'text', 'position', 'bounds', 'anchors', 'photos'}
    final_map = {'map': {key: value for key, value in world.get('map', {}).items() if key in map_fields},
                 'placesDocument': {'buildings': [{key: value for key, value in place.items() if key in place_fields}
                                                for place in world.get('placesDocument', {}).get('buildings', [])]},
                 'edits': world.get('edits', []), 'deletedStatuses': world.get('deletedStatuses', {})}
    game = {table: clean(values) for table, values in source.items() if table in GAME_TABLES and table not in ('model_calls', 'npc_portrait_jobs')}
    game['model_calls'] = calls
    game['metadata'] = [row for row in game.get('metadata', []) if row['key'].startswith(
        ('npc-source:', 'awakened:', 'profile-relations:', 'profile-paused:', 'actor-disabled:', 'canonical-profile:'))]
    game['npc_portrait_jobs'] = [clean({key: row[key] for key in ('id', 'actor_id', 'state', 'photo', 'sha256', 'model') if key in row})
                                 for row in source.get('npc_portrait_jobs', []) if row.get('photo')]
    # A lease, retry counter and prompt do not describe what happened in the game.
    for row in game.get('tasks', []):
        for key in ('lease', 'lease_until', 'trigger_key', 'generation', 'audience', 'draft'):
            row.pop(key, None)
        for key in ('proposal',):
            if row.get(key):
                row[key] = clean(parsed(row[key]))
    opening = {table: clean(values) for table, values in initial.get('game', {}).items()
               if table in GAME_TABLES and table != 'npc_portrait_jobs'}

    people = {row.get('character_id') for row in source.get('actors', []) + initial.get('game', {}).get('actors', []) if row.get('character_id')}
    revisions, authors = set(), set()
    for snapshot in (initial.get('accounts', {}), archive['source']['accounts']):
        for profile in snapshot.get('character_profiles', []):
            revisions.add((profile['id'], profile.get('revision')))
    for change in archive.get('changes', {}).get('profiles', []):
        for row in (change.get('before_row'), change.get('after_row')):
            row = parsed(row)
            if not row:
                continue
            if row.get('character_id'):
                people.add(row['character_id'])
            if change['source_table'] == 'characters':
                people.add(row['id'])
            if change['source_table'] == 'character_profiles':
                revisions.add((row['id'], row.get('revision')))
                authors.add(row.get('author_id'))
    for change in archive.get('changes', {}).get('game', []):
        if change['source_table'] == 'actors':
            for row in (change.get('before_row'), change.get('after_row')):
                row = parsed(row)
                if row and row.get('character_id'):
                    people.add(row['character_id'])
    related_profiles = {row['id'] for snapshot in (initial.get('accounts', {}), archive['source']['accounts'])
                        for row in snapshot.get('character_profiles', []) if row['character_id'] in people}
    for change in archive.get('changes', {}).get('profiles', []):
        if change['source_table'] == 'character_profiles':
            for row in (change.get('before_row'), change.get('after_row')):
                row = parsed(row)
                if row:
                    related_profiles.add(row['id'])
    revisions = {key for key in revisions if key[0] in related_profiles}

    def accounts_snapshot(snapshot):
        profiles = [row for row in snapshot.get('character_profiles', []) if row['character_id'] in people]
        profile_ids = related_profiles
        data = {'character_profiles': clean(profiles)}
        for table, values in snapshot.items():
            if table not in ACCOUNT_TABLES or table == 'character_profiles':
                continue
            if table == 'characters':
                values = [row for row in values if row['id'] in people]
            elif table == 'character_profile_history':
                values = [row for row in values if (row['profile_id'], row['revision']) in revisions]
            else:
                values = [row for row in values if row.get('profile_id') in profile_ids or row.get('character_id') in people]
            data[table] = clean(values)
        authors.update(row.get('author_id') for row in profiles)
        data['users'] = [{key: row.get(key) for key in ('id', 'username')} for row in snapshot.get('users', []) if row['id'] in authors]
        return data

    def changes(namespace, allowed):
        result = []
        for change in archive.get('changes', {}).get(namespace, []):
            table = change['source_table']
            if table not in allowed:
                continue
            before, after = change.get('before_row'), change.get('after_row')
            before, after = clean(parsed(before)), clean(parsed(after))
            if before and after:
                identity = {key for key in ('id', 'profile_id', 'character_id', 'actor_id', 'revision', 'resource', 'source_actor_id', 'target_actor_id') if key in after}
                modified = {key for key in set(before) | set(after) if before.get(key) != after.get(key)}
                if not modified:
                    continue
                before = {key: before.get(key) for key in modified | identity if key in before}
                after = {key: after.get(key) for key in modified | identity if key in after}
            elif after and any(after == row for row in game.get(table, [])) and namespace == 'game':
                continue
            result.append({'source_table': table, 'operation': change['operation'], 'before_row': before,
                           'after_row': after, 'created_at': change['created_at']})
        return result

    session = dict(archive['session'], counts=dict(archive['session']['counts']))
    session['counts']['characters'] = len(game.get('actors', []))
    for label, table in (('news', 'news'), ('messages', 'messages'), ('directMessages', 'direct_messages')):
        session['counts'][label] = len(game.get(table, []))
    return {'schemaVersion': 2, 'kind': 'tiankang-game-log', 'session': session,
            'initialState': {'game': opening, 'accounts': accounts_snapshot(initial.get('accounts', {}))},
            'source': {'game': game, 'accounts': accounts_snapshot(archive['source']['accounts'])},
            'changes': {'game': changes('game', JOURNAL_TABLES), 'profiles': changes('profiles', ACCOUNT_TABLES)},
            'map': {'revision': final_world['revision'] if final_world else 0, 'state': final_map}}


def dialogue_rows(game):
    """One entry per utterance; model output already in a chat is not repeated."""
    result, spoken = [], set()
    tasks = {row['id']: row for row in game.get('tasks', [])}
    direct = {row['id']: row for row in game.get('direct_messages', [])}
    for table, kind in (('communications', 'communication'), ('direct_messages', 'communication'), ('messages', 'message')):
        for row in game.get(table, []):
            item = dict(row)
            item['text'] = text(item.get('text', ''))
            task_id = item.get('task_id') or item.get('source_task_id')
            if table == 'direct_messages' and item.get('response_to'):
                task_id = task_id or direct.get(item['response_to'], {}).get('delivery_task_id')
            if table == 'messages' and item.get('role') in ('npc', 'faction') and task_id and (task_id, item['text']) in spoken:
                continue
            if table == 'direct_messages':
                item['id'] = 'direct-' + str(item['id'])
                item['channel'] = 'direct'
            result.append({'type': kind, 'at': item.get('created_at', 0), 'data': item})
            spoken.add((task_id, item['text']))
    for call in game.get('model_calls', []):
        words = narrative(call.get('output'))
        if not words and not call.get('error'):
            continue
        if (call.get('task_id'), words) in spoken and not call.get('error'):
            continue
        task = tasks.get(call.get('task_id'), {})
        item = dict(call, actor_id=task.get('actor_id'), output=words)
        result.append({'type': 'model_call', 'at': call.get('created_at', 0), 'data': item})
        spoken.add((call.get('task_id'), words))
    return result


def export_text(archive, replay):
    session = archive['session']
    zone = timezone(timedelta(hours=8))

    def date(at):
        return datetime.fromtimestamp(at / 1000, zone).strftime('%Y-%m-%d %H:%M:%S') if at else ''

    names = {row['id']: row['name'] for row in replay['characters']}
    out = [f"第 {session['number']} 轮", f"{date(session['startedAt'])} 至 {date(session['endedAt'])}", '', '新闻']
    for row in replay['news']:
        out.extend([date(row.get('created_at')), text(row.get('title', '')), text(row.get('body', '')), ''])
    out.append('Agent 对话')
    for entry in sorted(dialogue_rows(archive['source']['game']), key=lambda row: row['at']):
        row = entry['data']
        who = names.get(row.get('sender_actor_id') or row.get('actor_id'), '')
        recipient = names.get(row.get('recipient_actor_id'), '')
        role = LABELS.get(row.get('role') or row.get('phase'), row.get('role') or '')
        out.append(' '.join(filter(None, (date(entry['at']), who, role, ('→ ' + recipient) if recipient else ''))))
        out.extend([text(row.get('text') or narrative(row.get('output')) or ''), narrative(row.get('error') or ''), ''])
    out.append('人物档案')
    for row in replay['characters']:
        description = text(row.get('description', ''))
        if any(text(profile.get('text', '')) == description for profile in row.get('profiles', [])):
            description = ''
        out.extend([row['name'], description, text(row.get('status', ''))])
        for profile in row.get('profiles', []):
            out.extend([profile.get('title', ''), profile.get('authorName', ''), text(profile.get('text', ''))])
            for version in profile.get('history', []):
                if version.get('text') != profile.get('text'):
                    out.extend([f"第 {version['revision']} 版", text(version.get('text', ''))])
        out.append('')
    represented = {profile['id'] for row in replay['characters'] for profile in row.get('profiles', [])}
    for profile in replay['profiles']:
        if profile['id'] not in represented:
            out.extend([profile.get('characterName', ''), profile.get('title', ''), profile.get('authorName', ''), text(profile.get('text', '')), ''])
    out.append('事件与裁定')
    for row in replay['events']:
        out.extend([date(row.get('created_at')), text(row.get('summary', '')), ''])
    for row in archive['source']['game'].get('game_adjudications', []):
        out.extend(filter(None, (facts(row.get(key)) for key in ('task_type', 'difficulty', 'assessment', 'actual_cost', 'evidence'))))
    for table in ('game_director_followup_audit', 'game_director_agenda', 'game_projects', 'game_commitments', 'game_institutions'):
        for row in archive['source']['game'].get(table, []):
            out.extend(filter(None, (facts(row.get(key)) for key in ('name', 'title', 'summary', 'text', 'goal', 'reason', 'authority', 'state'))))
    # One final map. No initial map or intermediate versions in either export.
    out.extend(['', '地图最终状态'])
    state = archive.get('map', {}).get('state', {})
    for place in state.get('placesDocument', {}).get('buildings', []):
        out.append(' '.join(str(place.get(key, '')) for key in ('id', 'name', 'status') if place.get(key)))
        for key in ('text', 'description', 'position', 'bounds', 'anchors', 'coordinates', 'x', 'y', 'geometry'):
            if place.get(key) is not None:
                value = place[key]
                out.append(text(value) if isinstance(value, str) else dump(value))
    # Map layers/geometry contain coordinates; preserve them once in plain UTF-8.
    for key in ('map', 'edits', 'deletedStatuses'):
        if state.get(key):
            out.append(key + ': ' + dump(state[key]))
    return '\n'.join(line for index, line in enumerate(out) if line or (index and out[index-1])) + '\n'


def facts(value):
    """Read the actual assessment/cost prose without JSON presentation syntax."""
    value = parsed(value)
    if isinstance(value, str):
        return text(value)
    if isinstance(value, list):
        return '\n'.join(filter(None, (facts(item) for item in value)))
    if isinstance(value, dict):
        return '\n'.join(filter(None, (facts(item) for key, item in value.items()
                                       if not key.lower().endswith(('id', 'ids', 'revision')))))
    return str(value) if value is not None else ''
