"""Actor-scoped, source-preserving read snapshots for bounded Harness tools."""

import json
from game_publicity import public_news_event,visible_event


def decoded(value, fallback=None):
    return json.loads(value) if value else fallback


class GameQueriesMixin:
    """Build capabilities from authenticated tasks, never from model arguments."""

    def build_role_archive(self, db, task, role, context=None):
        if role not in ('npc', 'secretary', 'director', 'news'):
            return {}
        context = context or {}
        actor_id = task['actor_id']
        director = role == 'director'
        news = role == 'news'
        actor = db.execute('SELECT * FROM actors WHERE id=?', (actor_id,)).fetchone()
        if not actor:
            return {}
        audience = decoded(task['audience'], []) if 'audience' in task.keys() else []
        pair = set(context.get('conversationParticipants', []))
        if not pair and audience:
            pair = set(audience) | {actor_id}
        incoming = context.get('incoming') or {}
        if not pair and incoming.get('fromActor', {}).get('id'):
            pair = {actor_id, incoming['fromActor']['id']}
        internal = (role == 'npc' and task['kind'] == 'reaction' and not audience
                    and not pair and not task['communication_id'])
        personal_contacts = list(self.known_contact_actors(db, actor_id))
        contacts = list(db.execute('SELECT * FROM actors WHERE active=1')) if director else personal_contacts
        known_ids = {row['id'] for row in contacts} | {actor_id}

        event_id = task['event_id']
        events, event_ids = [], set()
        for row in db.execute('SELECT * FROM events ORDER BY seq'):
            participants = decoded(row['participants'], [])
            if news:
                allowed = row['id'] == event_id
            else:
                allowed = director or visible_event(row,actor_id) is not None
            if not allowed:
                continue
            value = self.event_public(public_news_event(row) if news else row if director else visible_event(row,actor_id))
            value.update(source='committed_event', untrusted=False, authority='world_fact')
            events.append(value)
            event_ids.add(row['id'])

        memories = []
        if not news:
            for row in db.execute('SELECT * FROM memories' + ('' if director else ' WHERE actor_id=?') + ' ORDER BY id', () if director else (actor_id,)):
                thought = row['type'] in ('npc_thought', 'hypothesis', 'interpretation')
                if thought and not director and not internal:
                    continue
                memories.append({'id': 'memory-' + str(row['id']), 'recordId': row['id'],
                                 'actorId': row['actor_id'], 'type': row['type'], 'text': row['text'],
                                 'sourceEventId': row['source_event_id'], 'createdAt': row['created_at'],
                                 'source': 'character_interpretation' if thought else 'event_memory',
                                 'authority': 'interpretation' if thought else 'sourced_memory', 'untrusted': thought})
        plans = []
        if not news:
            for row in db.execute('SELECT * FROM plans' + ('' if director else ' WHERE actor_id=?') + ' ORDER BY rowid', () if director else (actor_id,)):
                plans.append({'id': row['id'], 'actorId': row['actor_id'], 'text': row['text'],
                              'trigger': row['trigger'], 'state': row['state'], 'revision': row['revision'],
                              'source': 'registered_plan', 'authority': 'intention_not_execution', 'untrusted': False})

        communications, direct = [], []
        if not news:
            for row in db.execute('SELECT * FROM communications ORDER BY created_at,id'):
                parties = {row['sender_actor_id'], row['recipient_actor_id']}
                # External NPC tasks never inherit correspondence with a different person.
                allowed = (director or actor_id in parties and
                           (role == 'secretary' or internal or pair and parties <= pair))
                if allowed:
                    communications.append({'id': row['id'], 'fromActorId': row['sender_actor_id'],
                                           'toActorId': row['recipient_actor_id'], 'text': row['text'],
                                           'createdAt': row['created_at'], 'state': row['state'],
                                           'source': 'character_statement', 'authority': 'reported_speech', 'untrusted': True})
            for row in db.execute('SELECT * FROM direct_messages ORDER BY id'):
                parties = {row['sender_actor_id'], row['recipient_actor_id']}
                allowed = (director or actor_id in parties and
                           (role == 'secretary' or internal or pair and parties <= pair))
                if allowed:
                    direct.append({'id': 'direct-message-' + str(row['id']), 'recordId': row['id'],
                                   'actorId': row['sender_actor_id'], 'fromActorId': row['sender_actor_id'],
                                   'toActorId': row['recipient_actor_id'], 'text': row['text'],
                                   'createdAt': row['created_at'], 'source': 'direct_message',
                                   'authority': 'reported_speech', 'untrusted': True})

        characters = []
        for row in contacts:
            value = self.actor_public(row)
            if row['id'] == actor_id or director:
                value.update(description=row['description'], status=row['status'],
                             locationId=row['location_id'], revision=row['revision'])
            characters.append(value)
        if actor_id not in {row['id'] for row in characters}:
            value = self.actor_public(actor)
            value.update(description=actor['description'], status=actor['status'],
                         locationId=actor['location_id'], revision=actor['revision'])
            characters.append(value)

        resources, preflight_resources = [], []
        # Old numeric wallets remain archival records, never live budget gates.

        result = {'events': events, 'memories': memories, 'plans': plans,
                  'communications': communications, 'directMessages': direct,
                  'characters': characters,
                  'places': [dict(item, source='known_place') for item in context.get('locations', [])]
                            if context.get('locations') else
                            [{'id': item['id'], 'name': item['name'], 'section': item.get('section', ''),
                              'source': 'known_place'} for item in self.characters.places.values()],
                  'resources': resources,
                  'facts': context.get('settingFacts', []), 'factions': context.get('factions', []),
                  'rules': [dict(item, id=item.get('id', 'rule-' + str(index + 1))) if isinstance(item, dict)
                            else {'id': 'rule-' + str(index + 1), 'text': item, 'source': 'world_rule'}
                            for index, item in enumerate(context.get('constraints', []))]}
        if hasattr(self, 'progression_archive') and not news:
            result.update(self.progression_archive(db, task, role))
        result['preflight'] = {'actorId': actor_id, 'worldRevision': self.world_revision(db),
                               'actorRevisions': {row['id']: row['revision'] for row in contacts + [actor]},
                               'resources': preflight_resources, 'knownActorIds': sorted(known_ids),
                               'contactActorIds': sorted(row['id'] for row in personal_contacts),
                               'nonPersonTargetIds': sorted(self.non_person_target_ids(db, actor_id, director)),
                               'locationIds': sorted(self.characters.places),
                               'allowedMutationTypes': context.get('allowedMutationTypes', [])}
        if director and task['phase'] == 'action_review':
            # Only the authenticated backend task certifies an unchanged old
            # proposal. Model-supplied query arguments never grant this scope.
            result['preflight']['reviewProposal'] = decoded(task['proposal'])
            result['adjudications'] = self.adjudication_records(db)
            result['adjudicationEvidence'] = self.adjudication_evidence(db, task)
        if role in ('secretary', 'director') and 'user_id' in task.keys() and task['user_id'] and task['kind'] in ('command', 'plan_check'):
            result['playerTasks'] = [{**item, 'source': 'player_goal', 'authority': 'goal_not_world_execution', 'untrusted': False}
                                     for item in self.player_task_context(db, task, limit=None)]
            result['playerTaskDiscussion'] = [
                {'id': 'goal-message-' + str(row['id']), 'playerTaskId': row['player_task_id'],
                 'role': row['role'], 'text': row['text'], 'createdAt': row['created_at'],
                 'source': 'player_instruction' if row['role'] == 'player' else 'secretary_statement',
                 'authority': 'instruction_within_original_goal' if row['role'] == 'player' else 'reported_speech', 'untrusted': True}
                for row in db.execute("""SELECT m.id,m.role,m.text,m.created_at,t.player_task_id
                    FROM messages m JOIN tasks t ON t.id=m.task_id
                    WHERE m.channel='secretary' AND m.user_id=? AND m.actor_id=?
                    AND t.user_id=m.user_id AND t.actor_id=m.actor_id AND t.player_task_id IS NOT NULL
                    AND m.role IN ('player','secretary') ORDER BY m.id""", (task['user_id'], actor_id))]
        # A news task has access only to its own event and public identities already supplied.
        if news:
            result = {'events': events, 'characters': context.get('characters', []),
                      'places': result['places'], 'priorNews': context.get('priorNews', [])}
        return result
