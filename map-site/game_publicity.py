"""Separate a private commission from facts actually observed in public."""
import json
import re

from auth import AccountError
from game_content_policy import narration_issue

def public_scene(summary):
    from game import world_contract
    rules=world_contract().get('publicObservation',{})
    return any(not re.search(rules.get('notObservedPattern',r'(?!)'),part) and
               any(re.search(pattern,part) for pattern in rules.get('witnessPatterns',[]))
               for part in re.split('[，。！？；\n]',summary))

def observation(row):
    raw=row['public_observation'] if 'public_observation' in row.keys() else None
    return json.loads(raw) if raw else None

def public_news_event(row):
    """The newsroom receives a public projection, never the private commission."""
    visible=observation(row)
    if not visible:return row
    result=dict(row)
    publications=[item for item in json.loads(row['mutations'] or '[]') if item['type']=='publication']
    result.update(summary=visible['summary'],visibility='public',participants=json.dumps([row['actor_id']]),
        related='[]',mutations=json.dumps(publications,ensure_ascii=False),resolution=None,
        news_value_reason=visible['evidence'])
    return result

def visible_event(row,actor_id):
    if not row:return None
    if actor_id in json.loads(row['participants'] or '[]'):return row
    if observation(row):return public_news_event(row)
    return row if row['visibility']=='public' else None

class GamePublicityMixin:
    def _init_publicity(self,db):
        for table in ('tasks','events'):
            if 'public_observation' not in {row['name'] for row in db.execute('PRAGMA table_info('+table+')')}:
                db.execute('ALTER TABLE '+table+' ADD COLUMN public_observation TEXT')
                for operation in ('insert','update','delete'):
                    db.execute('DROP TRIGGER IF EXISTS archive_'+table+'_'+operation)

    @staticmethod
    def validate_narration(text,source=None):
        if narration_issue(text,source):raise AccountError('正文含保护性补白，请直接说明实际动作、结果和必要的阻碍。')

    def validate_public_observation(self,value,approved,proposal,summary=''):
        from game import fields,text_value
        if value is None:
            if approved and (proposal['visibility']=='public' or public_scene(summary)) and not any(item['type']=='message_send' for item in proposal['mutations']):
                raise AccountError('公众可见的行动须给出实际可报道事实。')
            return None
        if not approved:raise AccountError('尚未实施的行动不能生成公开现场事实。')
        fields(value,{'summary','evidence'}|({'map'} if isinstance(value,dict) and 'map' in value else set()))
        text_value(value['summary'],1200);text_value(value['evidence'],400)
        self.validate_narration(value['summary'])
        if not value['summary'].strip() or not value['evidence'].strip():raise AccountError('公开事实须说明实际发生的事情及其可见依据。')
        if 'map' in value:
            from game_map import validate_map_context
            with self.connect() as db:
                previous={r['event_id'] for r in db.execute("SELECT event_id FROM news WHERE visibility='public'")}
            validate_map_context(value['map'],set(self.characters.active_places()),previous)
            self.validate_narration(value['map']['impact']['reason'])
            if value['map']['chain']:self.validate_narration(value['map']['chain']['title'])
        return value

    def deliver_public_brief(self,db,event):
        if not event['publish_news']:return False
        public=public_news_event(event)
        if public['visibility']!='public':return False
        from game import unpack
        brief={'title':'','body':public['summary'],'eventId':public['id'],
               'visibility':'public','participants':unpack(public['participants'])}
        self.validate_news(brief,public)
        inserted=db.execute('INSERT OR IGNORE INTO news(event_id,title,body,visibility,participants,created_at) VALUES (?,?,?,?,?,?)',
            (event['id'],'',brief['body'],'public',public['participants'],event['created_at'])).rowcount
        db.execute('UPDATE tasks SET brief_published=1 WHERE id=?',(event['task_id'],))
        if inserted:self.enqueue_news_sweep(db,public)
        return bool(inserted)
