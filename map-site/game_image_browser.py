"""One authenticated browser, one fixed Chat conversation, durable image jobs."""
import base64
import hashlib
import json
import re
import secrets
import time

from auth import AccountError

CHAT_URL = 'https://chatgpt.com/c/00000000-0000-4000-8000-000000000000'
IMAGE_MODEL = 'chatgpt-chat-browser'
MAX_IMAGE_BYTES = 8 * 1024 * 1024
CLIENT = re.compile(r'[a-zA-Z0-9_-]{16,100}\Z')
ERRORS = {'login':'请在浏览器登录 ChatGPT。', 'quota':'ChatGPT 生图额度暂不可用。',
    'captcha':'请在浏览器完成验证。', 'conversation':'固定生图对话不可用。',
    'download':'图片尚未取回，已保留原任务。', 'interface':'生图页面需要检查。',
    'network':'浏览器连接暂时中断。', 'refused':'本次图片未生成。', 'cancelled':'任务已取消。', 'paused':'生图已暂停。'}

def source_hash(actor):
    value={key:actor.get(key,'') for key in ('name','description','profile_title')}
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False).encode('utf-8')).hexdigest()

class BrowserPortraitGenerator:
    model=IMAGE_MODEL
    cost=0
    def configured(self):
        # A browser claims the outbox; no server-side image provider is called.
        return False

class ImageBrowserMixin:
    def _init_image_browser(self,db):
        db.execute('''CREATE TABLE IF NOT EXISTS image_browser_bridge (
            singleton INTEGER PRIMARY KEY CHECK(singleton=1), chat_url TEXT NOT NULL,
            client_id TEXT, heartbeat_at INTEGER NOT NULL DEFAULT 0,
            active_job_id TEXT, error TEXT NOT NULL DEFAULT '')''')
        db.execute('INSERT OR IGNORE INTO image_browser_bridge(singleton,chat_url) VALUES (1,?)',(CHAT_URL,))
        columns={row['name'] for row in db.execute('PRAGMA table_info(npc_portrait_jobs)')}
        for name,kind in (('source_hash',"TEXT NOT NULL DEFAULT ''"),('browser_stage',"TEXT NOT NULL DEFAULT ''"),
                          ('browser_message',"TEXT NOT NULL DEFAULT ''"),('browser_client',"TEXT NOT NULL DEFAULT ''")):
            if name not in columns: db.execute('ALTER TABLE npc_portrait_jobs ADD COLUMN '+name+' '+kind)
        # Preserve the original reservation when an old provider was interrupted.
        db.execute("""UPDATE npc_portrait_calls SET state='unknown',error='旧生图请求未结算，待核。'
            WHERE state='reserved' AND model!=? AND job_id IN
            (SELECT id FROM npc_portrait_jobs WHERE state='generating' AND browser_stage='')""",(IMAGE_MODEL,))
        db.execute("""UPDATE npc_portrait_jobs SET state='queued',lease=NULL,lease_until=NULL
            WHERE state='generating' AND browser_stage='' AND model!=?""",(IMAGE_MODEL,))

    @staticmethod
    def _browser_payload(payload,keys):
        from game import fields
        fields(payload,set(keys))
        client=payload.get('clientId')
        if not isinstance(client,str) or not CLIENT.fullmatch(client): raise AccountError('浏览器标识无效。')
        if payload.get('chatUrl')!=CHAT_URL: raise AccountError('请使用固定的生图对话。',409)
        return client

    @staticmethod
    def _browser_owned(db,client):
        bridge=db.execute('SELECT * FROM image_browser_bridge WHERE singleton=1').fetchone()
        if bridge['client_id']!=client: raise AccountError('生图已连接到另一浏览器。',409)
        return bridge

    def image_browser_status(self,user):
        self.require_owner(user)
        with self.connect() as db:
            bridge=db.execute('SELECT * FROM image_browser_bridge WHERE singleton=1').fetchone()
            counts={row['state']:row['n'] for row in db.execute('SELECT state,COUNT(*) AS n FROM npc_portrait_jobs GROUP BY state')}
            paused=bridge['error']==ERRORS['paused']
            return {'provider':IMAGE_MODEL,'chatUrl':bridge['chat_url'],
                'connected':bool(not paused and bridge['client_id'] and int(time.time())-bridge['heartbeat_at']<90),'paused':paused,
                'pending':counts.get('queued',0),'generating':counts.get('generating',0),
                'ready':counts.get('ready',0),'failed':counts.get('failed',0),
                'activeJobId':bridge['active_job_id'],'error':'' if paused else bridge['error'],
                'apiCostPerImageCny':0,'billing':'chat_account'}

    def _browser_job_public(self,db,row):
        actor=db.execute('SELECT * FROM actors WHERE id=?',(row['actor_id'],)).fetchone()
        if actor and actor['portrait_url']:
            return None
        return {'id':row['id'],'actorId':row['actor_id'],'actorName':actor['name'] if actor else '人物照片',
            'prompt':'每个任务独立生成一张图片，不继承其他任务的人脸或服装；任务编号不得出现在图中。\n任务编号：'+row['id']+'\n'+row['prompt'],
            'lease':row['lease'],'stage':row['browser_stage'],'messageId':row['browser_message'],
            'sourceHash':row['source_hash'],'chatUrl':CHAT_URL,'retiredActor':not bool(actor)}

    def image_browser_poll(self,user,payload):
        self.require_owner(user)
        client=self._browser_payload(payload,{'clientId','chatUrl','canClaim'})
        if not isinstance(payload['canClaim'],bool): raise AccountError('浏览器状态无效。')
        now=int(time.time())
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            bridge=db.execute('SELECT * FROM image_browser_bridge WHERE singleton=1').fetchone()
            if bridge['client_id'] and bridge['client_id']!=client:
                raise AccountError('生图已连接到另一浏览器。',409)
            db.execute('UPDATE image_browser_bridge SET client_id=?,heartbeat_at=? WHERE singleton=1',(client,now))
            if bridge['error']==ERRORS['paused']:db.execute("UPDATE image_browser_bridge SET error='' WHERE singleton=1")
            if bridge['active_job_id']:
                row=db.execute('SELECT * FROM npc_portrait_jobs WHERE id=?',(bridge['active_job_id'],)).fetchone()
                job=self._browser_job_public(db,row) if row and row['state']=='generating' else None
                if job:
                    return {'job':job,'chatUrl':CHAT_URL,'paused':False}
                if row and row['state']=='generating' and row['model']==IMAGE_MODEL:
                    db.execute("UPDATE npc_portrait_jobs SET state='failed',browser_stage='retired',error='原任务已结束。' WHERE id=?",(row['id'],))
                    db.execute("UPDATE npc_portrait_calls SET state='settled',cost=0,error='原任务已结束。' WHERE id=?",(row['lease'],))
                db.execute('UPDATE image_browser_bridge SET active_job_id=NULL WHERE singleton=1')
                return {'job':None,'retiredJobId':bridge['active_job_id'],'chatUrl':CHAT_URL}
            if not payload['canClaim'] or self._game_status(db)['status'] not in ('running','not_started'):
                return {'job':None,'chatUrl':CHAT_URL,'paused':self._game_status(db)['status']=='paused'}
            self._queue_missing_npc_portraits(db)
            row=db.execute('''SELECT j.* FROM npc_portrait_jobs j JOIN actors a ON a.id=j.actor_id
                WHERE j.state='queued' AND a.active=1 AND a.portrait_url IS NULL
                AND NOT EXISTS(SELECT 1 FROM players p WHERE p.actor_id=a.id)
                ORDER BY j.created_at,j.id LIMIT 1''').fetchone()
            if not row: return {'job':None,'chatUrl':CHAT_URL,'paused':False}
            actor=dict(db.execute('SELECT * FROM actors WHERE id=?',(row['actor_id'],)).fetchone())
            lease=secrets.token_hex(16)
            db.execute("""UPDATE npc_portrait_jobs SET state='generating',model=?,lease=?,lease_until=NULL,
                browser_client=?,browser_stage='claimed',source_hash=?,attempts=attempts+1,error='',updated_at=? WHERE id=?""",
                (IMAGE_MODEL,lease,client,source_hash(actor),now,row['id']))
            db.execute("UPDATE actors SET portrait_state='generating' WHERE id=?",(row['actor_id'],))
            db.execute('''INSERT INTO npc_portrait_calls(id,job_id,day,state,reserved,model,created_at,session_id)
                VALUES (?,?,?,'reserved',0,?,?,?)''',(lease,row['id'],self.day(),IMAGE_MODEL,
                int(time.time()*1000),self._game_status(db)['sessionId']))
            db.execute("UPDATE image_browser_bridge SET active_job_id=?,error='' WHERE singleton=1",(row['id'],))
            row=db.execute('SELECT * FROM npc_portrait_jobs WHERE id=?',(row['id'],)).fetchone()
            return {'job':self._browser_job_public(db,row),'chatUrl':CHAT_URL,'paused':False}

    def _browser_current(self,db,payload,client):
        bridge=self._browser_owned(db,client)
        row=db.execute('SELECT * FROM npc_portrait_jobs WHERE id=?',(payload.get('jobId'),)).fetchone()
        if not row: raise AccountError('生图任务已结束。',409)
        if row['state']=='ready':
            if row['lease']!=payload.get('lease') or row['browser_client']!=client:
                raise AccountError('生图任务凭据无效。',409)
            return row
        if bridge['active_job_id']!=row['id'] or row['state']!='generating' or row['lease']!=payload.get('lease') or row['browser_client']!=client:
            raise AccountError('生图任务已失效。',409)
        return row

    def image_browser_sent(self,user,payload):
        self.require_owner(user)
        client=self._browser_payload(payload,{'clientId','chatUrl','jobId','lease','messageId'})
        message=payload.get('messageId')
        if not isinstance(message,str) or not re.fullmatch(r'[A-Za-z0-9_-]{8,200}',message): raise AccountError('生图消息标识无效。')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row=self._browser_current(db,payload,client)
            if row['browser_message'] and row['browser_message']!=message: raise AccountError('任务已经对应另一条消息。',409)
            if row['state']=='ready': return {'accepted':True,'jobId':row['id']}
            db.execute("UPDATE npc_portrait_jobs SET browser_stage='sent',browser_message=?,updated_at=? WHERE id=?",
                (message,int(time.time()),row['id']))
            db.execute("UPDATE image_browser_bridge SET heartbeat_at=?,error='' WHERE singleton=1",(int(time.time()),))
            return {'accepted':True,'jobId':row['id']}

    def image_browser_complete(self,user,payload):
        self.require_owner(user)
        client=self._browser_payload(payload,{'clientId','chatUrl','jobId','lease','messageId','photo'})
        value=payload.get('photo')
        if not isinstance(value,str) or len(value)>MAX_IMAGE_BYTES*4//3+128:
            raise AccountError('生成图片过大。',413)
        match=re.fullmatch(r'data:image/(?:png|jpeg|webp);base64,([A-Za-z0-9+/=]+)',value)
        if not match: raise AccountError('生成图片格式无效。')
        try:
            raw=base64.b64decode(match.group(1),validate=True)
            if len(raw)>MAX_IMAGE_BYTES: raise ValueError('size')
            from game_portraits import grayscale_png
            photo=grayscale_png(raw)
        except (ValueError,TypeError,OSError): raise AccountError('生成图片无效。') from None
        digest=hashlib.sha256(photo).hexdigest()
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row=self._browser_current(db,payload,client)
            if row['browser_message']!=payload.get('messageId') or not row['browser_message']:
                raise AccountError('图片尚未绑定原任务消息。',409)
            if row['state']=='ready':
                if row['sha256']!=digest: raise AccountError('任务已有另一张图片。',409)
                return {'ready':True,'jobId':row['id'],'sha256':digest,'reused':True}
            actor=db.execute('SELECT * FROM actors WHERE id=?',(row['actor_id'],)).fetchone()
            if not actor:
                self.npc_library.remember_photo(self.path,row['actor_id'],photo,'cache_only')
                db.execute("UPDATE npc_portrait_jobs SET state='ready',photo=?,sha256=?,browser_stage='cache_only',error='',updated_at=? WHERE id=?",
                    (photo,digest,int(time.time()),row['id']))
                db.execute("UPDATE npc_portrait_calls SET state='settled',cost=0,error='' WHERE id=?",(row['lease'],))
                db.execute("UPDATE image_browser_bridge SET active_job_id=NULL,error='' WHERE singleton=1")
                return {'ready':True,'cached':True,'jobId':row['id'],'sha256':digest}
            if actor['portrait_url'] or source_hash(dict(actor))!=row['source_hash']:
                db.execute("UPDATE npc_portrait_calls SET state='settled',cost=0,error='人物资料已更新，原图未采用。' WHERE id=?",(row['lease'],))
                db.execute("UPDATE npc_portrait_jobs SET state='failed',browser_stage='retired',error='人物资料已更新，原图未采用。' WHERE id=?",(row['id'],))
                if actor and not actor['portrait_url']:
                    db.execute("DELETE FROM npc_portrait_jobs WHERE id=?",(row['id'],))
                    self._queue_npc_portrait(db,actor['id'])
                db.execute('UPDATE image_browser_bridge SET active_job_id=NULL WHERE singleton=1')
                return {'ready':False,'retired':True,'jobId':row['id']}
            if db.execute('SELECT 1 FROM npc_portrait_jobs WHERE state=\'ready\' AND sha256=? AND actor_id!=?',(digest,row['actor_id'])).fetchone():
                raise AccountError('这张图片已属于另一人物。',409)
            db.execute("""UPDATE npc_portrait_jobs SET state='ready',photo=?,sha256=?,browser_stage='complete',
                error='',updated_at=? WHERE id=?""",(photo,digest,int(time.time()),row['id']))
            db.execute("UPDATE npc_portrait_calls SET state='settled',cost=0,error='' WHERE id=?",(row['lease'],))
            db.execute("UPDATE actors SET portrait_url=?,portrait_state='ready',portrait_revision=portrait_revision+1 WHERE id=?",
                ('npc-portrait:'+digest,row['actor_id']))
            self._remember_person(db,row['actor_id'])
            db.execute("UPDATE image_browser_bridge SET active_job_id=NULL,error='',heartbeat_at=? WHERE singleton=1",(int(time.time()),))
            return {'ready':True,'jobId':row['id'],'sha256':digest,'reused':False}

    def image_browser_error(self,user,payload):
        self.require_owner(user)
        client=self._browser_payload(payload,{'clientId','chatUrl','jobId','lease','code'})
        if payload.get('code') not in ERRORS: raise AccountError('生图错误类型无效。')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._browser_owned(db,client)
            if payload.get('jobId'):
                row=self._browser_current(db,payload,client)
                if payload['code'] in ('refused','cancelled'):
                    db.execute("UPDATE npc_portrait_jobs SET state='failed',error=? WHERE id=?",(ERRORS[payload['code']],row['id']))
                    db.execute("UPDATE npc_portrait_calls SET state='settled',cost=0,error=? WHERE id=?",(ERRORS[payload['code']],row['lease']))
                    db.execute("UPDATE actors SET portrait_state='failed' WHERE id=? AND portrait_url IS NULL",(row['actor_id'],))
                    db.execute('UPDATE image_browser_bridge SET active_job_id=NULL WHERE singleton=1')
            db.execute('UPDATE image_browser_bridge SET error=?,heartbeat_at=? WHERE singleton=1',
                (ERRORS[payload['code']],int(time.time())))
            return {'accepted':True,'error':ERRORS[payload['code']]}
