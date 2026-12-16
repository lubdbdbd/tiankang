"""Durable, actor-visible decisions and continuations of an authorized goal."""
import json
import re
import secrets
import time

from auth import AccountError


def pack(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def load(value, default=None):
    return json.loads(value) if value else default


class GameWorkflowMixin:
    @staticmethod
    def work_order_policy(task):
        return {'originalGoal': task['text'], 'mode': 'negotiate_then_decide_once',
                'scope': 'ordinary_preparation_and_fulfilment_in_one_resolution',
                'completion': 'Report the useful outcome requested, not a perfect implementation plan.',
                'constraints': 'Only player instructions and evidenced world restrictions are binding.',
                'continuation': 'A real external trigger needs a persisted plan or commitment; no immediate paperwork chain.'}

    def prepare_consultation(self, db, task, proposal):
        if task['consultation'] or not proposal.get('intent', {}).get('conversation'):
            return None
        goal = task['text'] + '\n' + proposal['intent']['goal']
        conversation = proposal['intent']['conversation']
        intent_targets = {conversation['targetId']} - {task['actor_id']}
        targets = intent_targets
        actors = [dict(row) for row in db.execute('SELECT * FROM actors WHERE active=1')
                  if (row['id'] in intent_targets or row['id'] in targets and row['name'] in goal)
                  and self.knows_actor(db, task['actor_id'], row['id'])
                  and not db.execute('SELECT 1 FROM players WHERE actor_id=?', (row['id'],)).fetchone()]
        target = next(iter(actors), None)
        if target is None:
            # An uninstantiated candidate is a private simulation of the named
            # public office. The director alone can make the meeting canonical.
            templates = self.people_templates()
            for candidate in templates.values():
                if candidate['id'] in targets or candidate.get('locationId') in targets and (candidate['name'] in goal or
                        any(title in goal and title in candidate['name'] for title in ('校长', '社长', '老板', '负责人'))):
                    existing = db.execute('SELECT * FROM actors WHERE id=?', (candidate['id'],)).fetchone()
                    if existing and db.execute('SELECT 1 FROM players WHERE actor_id=?', (existing['id'],)).fetchone():
                        continue
                    if existing and existing['active'] and not self.knows_actor(db, task['actor_id'], existing['id']):
                        if existing['visibility'] != 'public' or db.execute('SELECT 1 FROM players WHERE actor_id=?', (existing['id'],)).fetchone():
                            continue
                    target = {'id': candidate['id'], 'name': candidate['name'],
                              'description': candidate.get('description', ''), 'location_id': candidate.get('locationId'),
                              'provisional': not existing or not existing['active']}
                    break
        if target is None:
            locations = self.characters.active_places()
            selected = [locations[identity] for identity in targets if identity in locations]
            place = next((item for item in selected if item['name'] in goal), selected[0] if len(selected) == 1 else None)
            if place:
                title = next((word for word in ('校长', '社长', '老板', '负责人') if word in goal), '负责人')
                target = {'id': 'consultation-' + task['id'], 'name': place['name'] + title,
                          'description': '本次寻找的' + place['name'] + title + '。' + str(place.get('text', place.get('description', '')))[:1800],
                          'location_id': place['id'], 'provisional': True}
        if target is None:
            return None
        return {'target': {key: target.get(key) for key in ('id', 'name', 'description', 'location_id', 'provisional')},
                'request': conversation['message'], 'state': 'pending'}

    def work_order_context(self, task, role):
        with self.connect() as db:
            actor = db.execute('SELECT * FROM actors WHERE id=?', (task['actor_id'],)).fetchone()
            if not actor or not db.execute('SELECT 1 FROM players WHERE user_id=? AND actor_id=?', (task['user_id'], task['actor_id'])).fetchone():
                raise AccountError('在玩角色已更新。', 409)
            context = {'worldRevision': self.world_revision(db)}
            if task['phase'] == 'npc_consult':
                consultation = load(task['consultation'])
                if not consultation or consultation['state'] != 'pending':
                    raise AccountError('接洽事项不存在。')
                target = consultation['target']
                context.update(actor={'id': target['id'], 'name': target['name'], 'description': target['description']},
                               consultation={'message': consultation['request']},
                               visitor={'name': actor['name']}, authority='provisional_negotiation_no_world_changes')
            else:
                context['workOrder'] = self.work_order_policy(task)
                event = db.execute('SELECT * FROM events WHERE id=? AND actor_id=?', (task['event_id'], task['actor_id'])).fetchone()
                draft = load(task['draft'], {})
                source = db.execute('SELECT state FROM tasks WHERE id=? AND actor_id=? AND user_id=?',
                                    (draft.get('sourceTaskId'), task['actor_id'], task['user_id'])).fetchone() if not event else None
                if not event and not (source and source['state'] in ('failed', 'rejected') and draft.get('result')):
                    raise AccountError('汇报结果不存在。')
                personal = db.execute('SELECT * FROM secretaries WHERE user_id=?', (task['user_id'],)).fetchone()
                context.update(actor={'id': actor['id'], 'name': actor['name']},
                               secretary=self._secretary_settings(personal),
                               secretaryPrompt=self._secretary_settings(personal)['prompt'],
                               secretarySessionScope=__import__('hashlib').sha256((task['user_id'] + '\0' + actor['id']).encode()).hexdigest(),
                               result={'summary': event['summary'], 'resolution': load(event['resolution']),
                                       'feedback': load(task['review_feedback'])} if event else draft['result'],
                               authority='report_committed_result_only_no_actions')
        return context, []

    def complete_consultation(self, task, output):
        from game import fields, text_value
        fields(output, {'stance', 'message', 'terms', 'reason'})
        if output['stance'] not in ('accept', 'partial', 'decline') or not isinstance(output['terms'], list) or len(output['terms']) > 3:
            raise AccountError('接洽结果格式无效。')
        for value in [output['message'], output['reason']] + output['terms']:
            text_value(value, 600, empty=value == output['reason'])
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            active = db.execute("SELECT * FROM tasks WHERE id=? AND lease=? AND state='running' AND phase='npc_consult'", (task['id'], task['lease'])).fetchone()
            if not active:
                return
            consultation = load(active['consultation'])
            consultation.update(state='negotiated', response=output)
            db.execute("UPDATE tasks SET consultation=?,phase='action_review',state='queued',error='',lease=NULL,lease_until=NULL,updated_at=? WHERE id=?",
                       (pack(consultation), int(time.time() * 1000), task['id']))

    def enqueue_personal_report(self, db, task, event, feedback):
        report = self._new_task(db, task['actor_id'], task['text'], 'report', task['user_id'],
                                'report:' + task['id'] + ':' + event['id'], event['id'])
        db.execute("UPDATE tasks SET phase='secretary_report',work_order_version=1,review_feedback=? WHERE id=?",
                   (pack(feedback) if feedback else None, report['id']))
        self.inherit_player_task(db, report['id'], task['id'])

    def enqueue_failure_report(self, db, task):
        feedback = load(task['review_feedback'])
        summary = feedback['reason'] if feedback else '这件事还没办成，处理过程中暂时中断，已经完成的事项会保留。'
        report = self._new_task(db, task['actor_id'], task['text'], 'report', task['user_id'],
                                'failure-report:' + task['id'] + ':' + str(task['generation']))
        result = {'summary': summary, 'state': task['state'], 'resolution': None, 'feedback': feedback,
                  'nextStep': '可以重试这条委托。' if task['state'] == 'failed' else None}
        db.execute("UPDATE tasks SET phase='secretary_report',work_order_version=1,draft=? WHERE id=?",
                   (pack({'sourceTaskId': task['id'], 'result': result}), report['id']))
        self.inherit_player_task(db, report['id'], task['id'])

    def complete_personal_report(self, task, output):
        from game import fields, text_value
        fields(output, {'message'})
        message = text_value(output['message'], 1200)
        with self.connect() as source_db:
            source = source_db.execute('SELECT summary FROM events WHERE id=?',(task['event_id'],)).fetchone()
        self.validate_narration(message,dict(source) if source else None)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if not db.execute("SELECT 1 FROM tasks WHERE id=? AND lease=? AND state='running' AND phase='secretary_report'", (task['id'], task['lease'])).fetchone():
                return
            self._message(db, task['actor_id'], 'secretary', message, [task['actor_id']], task['id'], 'secretary', task['user_id'], 'personal-outcome')
            db.execute("UPDATE tasks SET phase='done',state='completed',message=?,error='',lease=NULL,lease_until=NULL,updated_at=? WHERE id=?",
                       (message, int(time.time() * 1000), task['id']))

    def _init_player_tasks(self, db):
        db.execute('''CREATE TABLE IF NOT EXISTS player_tasks (
            id TEXT PRIMARY KEY, user_id TEXT NOT NULL, actor_id TEXT NOT NULL,
            title TEXT NOT NULL, origin_task_id TEXT NOT NULL UNIQUE,
            needs_input INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL)''')
        if 'player_task_id' not in {row['name'] for row in db.execute('PRAGMA table_info(tasks)')}:
            db.execute('ALTER TABLE tasks ADD COLUMN player_task_id TEXT')
        db.execute('CREATE INDEX IF NOT EXISTS tasks_player_task ON tasks(player_task_id,created_at)')
        db.execute('CREATE INDEX IF NOT EXISTS player_tasks_owner ON player_tasks(user_id,actor_id,created_at)')
        # Migrate only proved action/workflow relationships. Similar wording is
        # not evidence that two independently issued goals are the same task.
        for task in db.execute("""SELECT * FROM tasks WHERE user_id IS NOT NULL AND kind='command'
                AND player_task_id IS NULL AND workflow_root_id IS NULL
                AND (proposal IS NOT NULL OR request_draft IS NOT NULL OR event_id IS NOT NULL)
                ORDER BY created_at,id""").fetchall():
            self.assign_player_task(db, task, {'id': None, 'title': task['text'][:240], 'needsInput': False}, legacy=True)
        for task in db.execute("SELECT * FROM tasks WHERE player_task_id IS NULL AND workflow_root_id IS NOT NULL").fetchall():
            self.inherit_player_task(db, task['id'], task['workflow_root_id'])
        for task in db.execute("SELECT * FROM tasks WHERE player_task_id IS NULL AND kind='plan_check'").fetchall():
            self.link_followup_player_task(db, task)

    def inherit_player_task(self, db, task_id, source_task_id):
        db.execute('''UPDATE tasks SET player_task_id=(SELECT player_task_id FROM tasks WHERE id=?)
            WHERE id=? AND user_id=(SELECT user_id FROM tasks WHERE id=?)
            AND actor_id=(SELECT actor_id FROM tasks WHERE id=?)''',
                   (source_task_id, task_id, source_task_id, source_task_id))

    def link_followup_player_task(self, db, task, source_kind=None, source_id=None):
        if task['player_task_id'] or not task['user_id']:
            return
        if not source_id and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='game_wakeups'").fetchone():
            wakeup = db.execute('SELECT source_kind,source_id FROM game_wakeups WHERE task_id=?', (task['id'],)).fetchone()
            if wakeup:
                source_kind, source_id = wakeup['source_kind'], wakeup['source_id']
        if not source_id and (task['trigger_key'] or '').startswith('plan:'):
            source_kind, source_id = 'plan', task['trigger_key'].split(':')[1]
        if source_kind == 'plan':
            row = db.execute('SELECT task_id AS source_task_id FROM plans WHERE id=?', (source_id,)).fetchone()
        elif source_kind in ('project', 'commitment'):
            row = db.execute('SELECT source_task_id FROM game_' + source_kind + 's WHERE id=?', (source_id,)).fetchone()
        else:
            row = None
        if row:
            self.inherit_player_task(db, task['id'], row['source_task_id'])

    def assign_player_task(self, db, task, item, working=False, legacy=False):
        from game import fields, text_value
        if item is None:
            # Internal continuations and progress checks retain their identity
            # even when this particular response is only a short conversation.
            return task['player_task_id']
        if not task['user_id'] or task['kind'] not in ('command', 'plan_check'):
            raise AccountError('此对话不能创建玩家任务。')
        fields(item, {'id', 'title', 'needsInput'})
        text_value(item['title'], 240)
        if not legacy:
            self.validate_direct_prose(item['title'])
        if type(item['needsInput']) is not bool:
            raise AccountError('任务补充状态无效。')
        identity = item['id'] or task['player_task_id']
        if item['id'] is not None:
            text_value(item['id'], 100)
        if identity:
            goal = db.execute('SELECT * FROM player_tasks WHERE id=? AND user_id=? AND actor_id=?',
                              (identity, task['user_id'], task['actor_id'])).fetchone()
            if not goal or task['player_task_id'] and task['player_task_id'] != identity:
                raise AccountError('任务不属于本人当前角色或与本次续办不一致。', 403)
        else:
            identity = 'player-task-' + secrets.token_hex(16)
            db.execute('INSERT INTO player_tasks(id,user_id,actor_id,title,origin_task_id,needs_input,created_at) VALUES (?,?,?,?,?,?,?)',
                       (identity, task['user_id'], task['actor_id'], item['title'].strip(), task['id'], int(item['needsInput']), task['created_at']))
        db.execute('UPDATE tasks SET player_task_id=? WHERE id=?', (identity, task['id']))
        db.execute('UPDATE player_tasks SET title=? WHERE id=?', (item['title'].strip(), identity))
        if working or item['needsInput']:
            db.execute('UPDATE player_tasks SET needs_input=? WHERE id=?', (int(item['needsInput']), identity))
        return identity

    def player_task_public(self, db, goal):
        jobs = db.execute('SELECT rowid AS run_sequence,* FROM tasks WHERE player_task_id=? ORDER BY rowid', (goal['id'],)).fetchall()
        if not jobs:
            return None
        # A committed action is complete for the player while its report is
        # being edited. Reporting failures cannot reopen an accomplished goal.
        report = lambda job: job['kind'] == 'report' or job['event_id'] and job['phase'] in ('news_write', 'news_review', 'publish', 'secretary_report')
        pending = [job for job in jobs if job['state'] in ('queued', 'running', 'waiting_budget', 'awaiting_player', 'awaiting_admin') and not report(job)]
        work = [job for job in jobs if job['kind'] != 'report']
        substantive = [job for job in work if job['proposal'] or job['request_draft'] or job['review_feedback'] is not None]
        decisive = (substantive or work or jobs)[-1]
        if not pending and decisive['state'] == 'failed' and not report(decisive):
            pending = [decisive]
        operation = (pending or jobs)[-1]
        result = self.task_public(operation)
        result.update(id=goal['id'], kind='player_task', playerTask=True, taskTitle=goal['title'], text=goal['title'],
                      operationTaskId=operation['id'], createdAt=goal['created_at'],
                      updatedAt=max(job['updated_at'] for job in jobs), hasAction=True)
        latest = db.execute('SELECT t.* FROM tasks t JOIN events e ON e.task_id=t.id WHERE t.player_task_id=? ORDER BY e.seq DESC LIMIT 1', (goal['id'],)).fetchone()
        if latest:
            outcome = self.task_public(latest)
            result['eventId'] = latest['event_id']
            if outcome.get('resolution'):
                result['resolution'] = outcome['resolution']
        outstanding = bool(db.execute("""SELECT 1 FROM plans p JOIN tasks t ON t.id=p.task_id
            WHERE t.player_task_id=? AND p.state='active' LIMIT 1""", (goal['id'],)).fetchone())
        outstanding = outstanding or any(db.execute('SELECT 1 FROM game_' + kind + "s p JOIN tasks t ON t.id=p.source_task_id WHERE t.player_task_id=? AND p.state='active' LIMIT 1", (goal['id'],)).fetchone() for kind in ('project', 'commitment'))
        decision = load(decisive['resolution'], {})
        feedback = load(decisive['review_feedback'])
        if decisive['work_order_version'] == 1 and decisive['event_id'] and (
                decision.get('outcome') == 'success' and feedback is None or
                feedback and feedback['disposition'] == 'complete'):
            # An attached reminder or future arrangement cannot reopen the
            # original goal after its director has explicitly completed it.
            outstanding = False
        if not pending:
            # Casual questions/status replies cannot finish, reject, or reopen
            # a goal. Only substantive work and its actual decision determine it.
            if goal['needs_input'] or feedback and feedback['disposition'] == 'clarify':
                result.update(state='awaiting_input', phase='discussion', error='')
            elif feedback and feedback['disposition'] in ('blocked', 'revise') or decisive['state'] == 'rejected':
                result.update(state='rejected', phase='done', error=self.task_public(decisive)['error'])
            elif outstanding or feedback and feedback['disposition'] == 'continue':
                result.update(state='waiting', phase='followup', error='')
            else:
                result.update(state='completed', phase='done', error='')
        return result

    def player_tasks(self, db, user_id, actor_id, history_limit=100):
        result = [self.player_task_public(db, goal) for goal in db.execute(
            'SELECT * FROM player_tasks WHERE user_id=? AND actor_id=? ORDER BY created_at DESC,id DESC', (user_id, actor_id)).fetchall()]
        active = [item for item in result if item and item['state'] not in ('completed', 'rejected')]
        history = sorted((item for item in result if item and item['state'] in ('completed', 'rejected')), key=lambda item: (item['updatedAt'], item['id']), reverse=True)
        return active + history[:history_limit]

    def player_task_context(self, db, task, limit=30):
        items = [{key: item[key] for key in ('id', 'taskTitle', 'state', 'message', 'createdAt', 'updatedAt')}
                 for item in self.player_tasks(db, task['user_id'], task['actor_id'], history_limit=None if limit is None else 100)]
        if limit is None:
            return items
        current_id = task['player_task_id'] if 'player_task_id' in task.keys() else None
        current = next((item for item in items if item['id'] == current_id), None)
        selected = ([current] if current else []) + [item for item in items if item is not current]
        return [{**item, 'message': item['message'][:240], 'messageTruncated': len(item['message']) > 240}
                for item in selected[:limit]]

    def finish_unneeded_news(self, task, reason):
        """End only the report branch; committed actions and published briefs persist."""
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self.require_started(db)
            active = db.execute("SELECT * FROM tasks WHERE id=? AND lease=? AND state='running' AND phase='news_review'",
                                (task['id'], task['lease'])).fetchone()
            if not active:
                raise AccountError('任务执行权已更新。', 409)
            event = db.execute('SELECT * FROM events WHERE id=? AND task_id=?', (active['event_id'], active['id'])).fetchone()
            if not event:
                raise AccountError('新闻缺少已提交的行动。')
            if any(item['type'] == 'publication' for item in load(event['mutations'], [])):
                from game import NewsRewrite
                raise NewsRewrite('已实际发表的广告或公告必须送达新闻流；稿件有误时修正，不能取消发表。')
            from game_publicity import public_news_event
            if event['publish_news'] and public_news_event(event)['visibility']=='public':
                self.deliver_public_brief(db,event)
            published = bool(db.execute('SELECT 1 FROM news WHERE event_id=?', (event['id'],)).fetchone())
            if not published:
                db.execute('UPDATE events SET publish_news=0 WHERE id=?', (event['id'],))
            db.execute("UPDATE tasks SET state='completed',phase='done',error='',publish_news=?,lease=NULL,lease_until=NULL,updated_at=? WHERE id=?",
                       (int(published), int(time.time() * 1000), task['id']))
            self._audit(db, {'id': 'system:news-review'}, 'finish-news',
                        {'taskId': task['id'], 'eventId': event['id'], 'reason': reason, 'preservedPublishedBrief': published})

    def validate_contact_participants(self, db, task, proposal):
        from game import NeedsDecision
        acting = db.execute('SELECT * FROM actors WHERE id=?', (task['actor_id'],)).fetchone()
        for participant in proposal['participants']:
            if self.knows_actor(db, task['actor_id'], participant) or task['admin_approved']:
                continue
            other = db.execute('SELECT * FROM actors WHERE id=? AND active=1', (participant,)).fetchone()
            if not other or not acting['location_id'] or acting['location_id'] != other['location_id']:
                raise NeedsDecision('接触陌生人物需要实际到达、引荐或其他可达依据。')
            self._check_people_access(db, task, other['name'], other['description'], other['location_id'], proposal['summary'])

    def _init_workflow(self, db):
        columns = {row['name'] for row in db.execute('PRAGMA table_info(tasks)')}
        for name, definition in (('review_feedback', 'TEXT'), ('request_draft', 'TEXT'),
                                 ('workflow_root_id', 'TEXT'), ('workflow_step', 'INTEGER NOT NULL DEFAULT 0'),
                                 ('workflow_revisions', 'INTEGER NOT NULL DEFAULT 0'), ('repair_phase', 'TEXT'),
                                 ('phase_repair_count', 'INTEGER NOT NULL DEFAULT 0'),
                                 ('work_order_version', 'INTEGER NOT NULL DEFAULT 0'), ('consultation', 'TEXT')):
            if name not in columns:
                db.execute('ALTER TABLE tasks ADD COLUMN ' + name + ' ' + definition)
        if 'step_key' not in {row['name'] for row in db.execute('PRAGMA table_info(messages)')}:
            db.execute("ALTER TABLE messages ADD COLUMN step_key TEXT NOT NULL DEFAULT ''")
        index = db.execute("SELECT sql FROM sqlite_master WHERE type='index' AND name='message_once'").fetchone()
        if index and 'step_key' not in index['sql']:
            db.execute('DROP INDEX message_once')
        db.execute('CREATE UNIQUE INDEX IF NOT EXISTS message_once ON messages(task_id,role,step_key)')
        self._init_player_tasks(db)

    def workflow_context(self, db, task):
        root_id = task['workflow_root_id'] or task['id']
        root = db.execute('SELECT actor_id,user_id,text FROM tasks WHERE id=?', (root_id,)).fetchone()
        if not root or root['actor_id'] != task['actor_id'] or root['user_id'] != task['user_id']:
            root_id, root = task['id'], task
        result = {'rootTaskId': root_id, 'originalGoal': root['text'],
                  'step': task['workflow_step'], 'revision': task['workflow_revisions'],
                  'authority': 'original_goal_only_no_new_commitments'}
        if task['player_task_id']:
            goal = db.execute('SELECT * FROM player_tasks WHERE id=? AND user_id=? AND actor_id=?',
                              (task['player_task_id'], task['user_id'], task['actor_id'])).fetchone()
            if goal:
                original = db.execute('SELECT text FROM tasks WHERE id=?', (goal['origin_task_id'],)).fetchone()
                result.update(playerTaskId=goal['id'], originalGoal=original['text'] if original else goal['title'], goal=goal['title'])
        if task['request_draft']:
            result['previousProposal'] = load(task['request_draft'])
        decision = load(task['review_feedback'])
        if decision:
            result['decision'] = decision
        if task['event_id'] and self.event_known(db, task['event_id'], task['actor_id']):
            result['completedEventId'] = task['event_id']
        return result

    def validate_action_feedback(self, db, task, value, approved, outcome=None):
        if value is None:
            if not approved or outcome in ('partial', 'failure'):
                raise AccountError('未获准行动需要明确原因及后续办法。')
            return None
        if not isinstance(value, dict) or set(value) != {'disposition', 'reason', 'nextSteps', 'basisEventIds'}:
            raise AccountError('行动反馈字段不匹配。')
        allowed = ('continue', 'complete', 'clarify', 'blocked') if approved else ('revise', 'clarify', 'blocked')
        if value['disposition'] not in allowed:
            raise AccountError('行动反馈与裁定结果不匹配。')
        texts = [value['reason']] + (value['nextSteps'] if isinstance(value['nextSteps'], list) else [])
        if not isinstance(value['nextSteps'], list) or not (0 if value['disposition'] == 'complete' else 1) <= len(value['nextSteps']) <= 4:
            raise AccountError('行动反馈需要一至四项具体后续办法。')
        for text in texts:
            if not isinstance(text, str) or not text.strip() or len(text) > 1500 or '\0' in text:
                raise AccountError('行动反馈正文无效。')
            self.validate_narration(text)
            if re.search(r'(?<![A-Za-z0-9_])(?:tkc?-[a-z0-9-]+|(?:event|task|npc|plan)-[a-z0-9-]+|actorId|worldRevision|submit_proposal|requiresAdmin)(?![A-Za-z0-9_])|'
                         r'玩家|机器人|人工智能|提示词|模型(?:输出|调用)|内部字段|导演审核', text, re.I):
                raise AccountError('行动反馈请使用本人可知的事实与自然称谓。')
        sources = value['basisEventIds']
        if not isinstance(sources, list) or len(sources) > 12 or any(not isinstance(source, str) for source in sources) or len(set(sources)) != len(sources):
            raise AccountError('行动反馈来源无效。')
        if any(not self.event_known(db, source, task['actor_id']) for source in sources):
            raise AccountError('行动反馈不可引用本人未知的事件。')
        return value

    @staticmethod
    def feedback_text(feedback):
        return feedback['reason'].strip() + '\n' + '\n'.join(step.strip() for step in feedback['nextSteps'])

    def record_action_feedback(self, task, feedback, approved, supplied=True):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self.require_started(db)
            active = db.execute("SELECT 1 FROM tasks WHERE id=? AND lease=? AND state='running'", (task['id'], task['lease'])).fetchone()
            if not active:
                return
            # JSON null is an explicit completed-goal decision; SQL NULL also
            # supports old settled calls that had no feedback contract.
            db.execute('UPDATE tasks SET review_feedback=? WHERE id=?', (pack(feedback) if feedback is not None or supplied else None, task['id']))
            if feedback and not approved and feedback['disposition'] in ('blocked', 'clarify') and task['user_id'] and task['kind'] in ('command', 'plan_check') and not task['work_order_version']:
                self._message(db, task['actor_id'], 'secretary', self.feedback_text(feedback), [task['actor_id']],
                              task['id'], 'secretary', task['user_id'], 'decision:' + str(task['generation']))

    def record_terminal_workflow_message(self, db, task, state):
        if task['kind'] == 'report' and task['user_id']:
            from game_content_policy import result_report
            event = db.execute('SELECT summary,resolution FROM events WHERE id=? AND actor_id=?', (task['event_id'], task['actor_id'])).fetchone()
            actor = db.execute('SELECT * FROM actors WHERE id=?',(task['actor_id'],)).fetchone()
            aliases=[actor['profile_title'] if 'profile_title' in actor.keys() else '',actor['name']] if actor else []
            text = result_report(event['summary'],aliases,load(event['resolution'],{}).get('outcome'),load(task['review_feedback'])) if event else load(task['draft'], {}).get('result', {}).get('summary')
            if text and db.execute('SELECT 1 FROM players WHERE user_id=? AND actor_id=?', (task['user_id'], task['actor_id'])).fetchone():
                self._message(db, task['actor_id'], 'secretary', text, [task['actor_id']],
                              task['id'], 'secretary', task['user_id'], 'personal-outcome')
            return
        if not task['user_id'] or task['kind'] not in ('command', 'plan_check'):
            return
        current = db.execute('SELECT * FROM tasks WHERE id=?', (task['id'],)).fetchone()
        if current['work_order_version'] and not db.execute('SELECT 1 FROM events WHERE task_id=?', (task['id'],)).fetchone():
            self.enqueue_failure_report(db, current)
            return
        committed = db.execute('SELECT 1 FROM events WHERE task_id=?', (task['id'],)).fetchone()
        if committed and current['phase'] in ('news_write', 'news_review', 'publish'):
            # The action receipt was already delivered. A report problem is
            # visible in the admin queue and must not ask the player to repeat it.
            return
        feedback = load(current['review_feedback'])
        if not feedback and '提案涉及尚未登记的人物。' in current['error']:
            feedback = {'disposition': 'blocked', 'reason': '这次安排尚未办成，办理对象和实际接洽途径还未落实。',
                        'nextSteps': ['可以先核实具体人物和接触途径，再按原目标继续办理。',
                                      '普通业务可改走已确认的公开营业渠道，无须预先认识全部经办人员。'], 'basisEventIds': []}
            db.execute('UPDATE tasks SET review_feedback=? WHERE id=?', (pack(feedback), task['id']))
            self._message(db, task['actor_id'], 'secretary', self.feedback_text(feedback), [task['actor_id']],
                          task['id'], 'secretary', task['user_id'], 'terminal:' + str(task['generation']))
            return
        if state == 'rejected' and feedback and feedback['disposition'] != 'continue':
            delivered = db.execute("SELECT 1 FROM messages WHERE task_id=? AND role='secretary' AND step_key=?",
                                   (task['id'], 'decision:' + str(current['generation']))).fetchone()
            if not delivered:
                self._message(db, task['actor_id'], 'secretary', self.feedback_text(feedback), [task['actor_id']],
                              task['id'], 'secretary', task['user_id'], 'terminal:' + str(current['generation']))
            return
        if committed:
            message = '已完成的办理结果已保存，后续处理暂时中断。可以重试这条指令，接着办理剩余事项。'
        else:
            error = current['error'] or ''
            if any(word in error for word in ('已变化', '已更新', '最新', '时间', '结算')):
                message = '这次行动未能办成，执行时相关人物或安排已经变化。需要按当前情况重新安排时间或接洽方式。'
            elif any(word in error for word in ('接触', '引荐', '认识', '人物', '唤起')):
                message = '这次未能完成会面，接洽对象或到访路径尚未落实。可以改走该机构的公开接待渠道，或由已认识的人引荐。'
            else:
                message = '这次办理未完成，处理过程中出现中断，尚未执行这项行动。可以重试原指令，已完成的事项会保留。'
        self._message(db, task['actor_id'], 'secretary', message, [task['actor_id']],
                      task['id'], 'secretary', task['user_id'], 'terminal:' + str(task['generation']))

    def enqueue_workflow_continuation(self, db, task, event):
        feedback = load(task['review_feedback'])
        if not task['user_id'] or task['kind'] not in ('command', 'plan_check'):
            return
        if task['work_order_version']:
            self.enqueue_personal_report(db, task, event, feedback)
            return
        if not feedback:
            self._message(db, task['actor_id'], 'secretary', event['summary'], [task['actor_id']],
                          task['id'], 'secretary', task['user_id'], 'outcome:' + str(task['generation']))
            return
        if feedback['disposition'] != 'continue':
            self._message(db, task['actor_id'], 'secretary', self.feedback_text(feedback), [task['actor_id']],
                          task['id'], 'secretary', task['user_id'], 'outcome:' + str(task['generation']))
            return
        workflow = self.workflow_context(db, task)
        from game import contract_limit
        if task['workflow_step'] >= contract_limit('maxWorkflowSteps', 8) - 1:
            final = dict(feedback, disposition='clarify')
            self._message(db, task['actor_id'], 'secretary', self.feedback_text(final), [task['actor_id']],
                          task['id'], 'secretary', task['user_id'], 'continuation-limit')
            return
        text = workflow['originalGoal']
        child = self._new_task(db, task['actor_id'], text, 'command', task['user_id'],
                               'workflow:' + workflow['rootTaskId'] + ':' + str(task['workflow_step'] + 1), event['id'])
        db.execute('UPDATE tasks SET workflow_root_id=?,workflow_step=?,review_feedback=? WHERE id=?',
                   (workflow['rootTaskId'], task['workflow_step'] + 1, pack(feedback), child['id']))
        self.inherit_player_task(db, child['id'], task['id'])

