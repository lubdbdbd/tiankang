"""Player-scoped cartography projected from published events and acquaintances."""
import json
import re
import unicodedata

from auth import AccountError

CATEGORIES={'recent':'最近新闻','ongoing':'持续中新闻','major':'重大影响新闻'}

def unpack(value,default=None):return json.loads(value) if value else default
def normalized(value):return re.sub(r'\s+','',unicodedata.normalize('NFKC',str(value or '')))
def short(value,length=180):return str(value or '').strip()[:length]

def validate_map_context(value,place_ids,previous_ids):
    if not isinstance(value,dict) or set(value)!={'placeIds','chain','impact'}:raise AccountError('新闻地图字段无效。')
    places=value['placeIds']
    if not isinstance(places,list) or len(places)>12 or any(not isinstance(i,str) or i not in place_ids for i in places) or len(set(places))!=len(places):raise AccountError('新闻地点须使用现有地点编号。')
    chain=value['chain']
    if chain is not None:
        if not isinstance(chain,dict) or set(chain)!={'title','state','previousEventIds'}:raise AccountError('新闻事件链字段无效。')
        if chain['state'] not in ('ongoing','ended') or not isinstance(chain['title'],str) or not 1<=len(chain['title'].strip())<=120:raise AccountError('新闻事件链状态或名称无效。')
        previous=chain['previousEventIds']
        if not isinstance(previous,list) or len(previous)>8 or any(not isinstance(i,str) or i not in previous_ids for i in previous) or len(set(previous))!=len(previous):raise AccountError('事件链只能连接已公开的新闻事件。')
    impact=value['impact']
    if not isinstance(impact,dict) or set(impact)!={'level','reason'} or impact['level'] not in ('normal','major') or not isinstance(impact['reason'],str) or len(impact['reason'])>500:raise AccountError('新闻影响字段无效。')
    if impact['level']=='major' and not impact['reason'].strip():raise AccountError('重大影响须说明已发生的公开影响。')
    return value

class GameMapMixin:
    def map_places(self):
        # Character selection intentionally exposes only names and IDs.
        # Cartography reads geometry from the same versioned place catalogue.
        active=self.characters.active_places()
        if not active:return {}
        provider=self.characters.places_provider
        document=provider() if callable(provider) else json.loads(self.characters.places_path.read_text(encoding='utf-8'))
        return {p['id']:p for p in document['buildings'] if p['id'] in active and p.get('status','visible') in ('visible','destroyed')}

    def _map_news(self,db,observer,places):
        rows=[]
        aliases={identity:{normalized(p['name']),*[normalized(v) for v in (p.get('locationEvidence') or {}).get('sourceTexts',[])]} for identity,p in places.items() if p.get('status') not in ('deleted','hidden')}
        for row in db.execute('''SELECT n.*,e.task_id,e.summary AS event_summary,e.public_observation,e.mutations
            FROM news n JOIN events e ON e.id=n.event_id ORDER BY n.seq'''):
            if row['visibility']!='public' and observer not in unpack(row['participants'],[]):continue
            visible=unpack(row['public_observation'],{}) or {}
            source=normalized(row['title']+' '+row['body']+' '+visible.get('summary','')+' '+visible.get('evidence',''))
            meta=visible.get('map') or {}
            locations=[identity for identity in meta.get('placeIds',[]) if identity in aliases]
            if not meta:locations.extend(identity for identity,names in aliases.items() if identity not in locations and any(len(name)>=2 and name in source for name in names))
            # Prefer specific sites over an enclosing administrative region.
            specific=[identity for identity in locations if places[identity].get('kind') not in ('region','district','area')]
            if specific:locations=specific
            chain=meta.get('chain')
            impact=meta.get('impact') or {'level':'normal','reason':''}
            rows.append({'id':row['seq'],'number':len(rows)+1,'eventId':row['event_id'],'title':row['title'],
                'body':row['body'],'visibility':row['visibility'],'createdAt':row['created_at'],'placeIds':locations,
                'scope':'places' if locations else 'unlocated','impact':impact,'chainSpec':chain,'taskId':row['task_id']})
        lookup={r['eventId']:r for r in rows};parent={identity:identity for identity in lookup}
        def find(x):
            while parent[x]!=x:parent[x]=parent[parent[x]];x=parent[x]
            return x
        def join(a,b):
            ra,rb=find(a),find(b)
            if ra!=rb:parent[ra]=rb
        # Public, durable projects also provide causal edges when old events
        # predate the explicit map annotation contract.
        public_projects={r['id']:dict(r) for r in db.execute("SELECT * FROM game_projects WHERE visibility='public'")}
        wakeups={r['task_id']:r['source_id'] for r in db.execute("SELECT task_id,source_id FROM game_wakeups WHERE task_id IS NOT NULL")}
        project_specs={}
        for row in rows:
            spec=row['chainSpec']
            if spec:
                for previous in spec['previousEventIds']:
                    if previous in lookup:join(row['eventId'],previous)
            project=public_projects.get(wakeups.get(row['taskId']))
            if project and project['source_event_id'] in lookup:
                join(row['eventId'],project['source_event_id'])
                project_specs[row['eventId']]={'title':short(lookup[project['source_event_id']]['title'] or lookup[project['source_event_id']]['body'],120),'state':'ongoing' if project['state']=='active' else 'ended','previousEventIds':[project['source_event_id']]}
        groups={}
        for row in rows:groups.setdefault(find(row['eventId']),[]).append(row)
        chains=[]
        for entries in groups.values():
            entries.sort(key=lambda n:n['id'])
            specs=[(r,r['chainSpec'] or project_specs.get(r['eventId'])) for r in entries if r['chainSpec'] or r['eventId'] in project_specs]
            chain=None
            if specs:
                final,spec=specs[-1]
                chain={'id':entries[0]['eventId'],'title':spec['title'],'state':spec['state'],
                    'eventIds':[r['eventId'] for r in entries],'newsIds':[r['id'] for r in entries],
                    'placeIds':list(dict.fromkeys(p for r in entries for p in r['placeIds'])),'updatedAt':final['createdAt']}
                chains.append(chain)
            for index,row in enumerate(entries):
                row['chain']=dict(chain,index=index+1,length=len(entries)) if chain else None
                row['category']='major' if row['impact']['level']=='major' else 'ongoing' if chain and chain['state']=='ongoing' else 'recent'
                row['categoryLabel']=CATEGORIES[row['category']]
                row.pop('chainSpec',None);row.pop('taskId',None)
        return rows,chains

    def map_scene(self,user):
        player=self.player(user,False)
        state=self.game_status()
        empty={'schemaVersion':1,'active':False,'sessionId':state.get('sessionId'),'playerId':None,'news':[],'characters':[],'chains':[],'locations':[]}
        if not player or not state['started']:return empty
        try:self.characters.resolve_playable(user['id'],player['id'])
        except AccountError:return empty
        places=self.map_places()
        with self.binding_guard(user['id'],player['id']),self.connect() as db:
            # The game view has the same acquaintance boundary for every
            # account, including an administrator playing a character.
            characters=[]
            for actor in self.known_contact_actors(db,player['id']):
                item=self.actor_public(actor);item['isPlayer']=actor['id']==player['id']
                if item['isPlayer']:item['locationId']=actor['location_id']
                characters.append(item)
            if not any(r['id']==player['id'] for r in characters):
                actor=db.execute('SELECT * FROM actors WHERE id=?',(player['id'],)).fetchone()
                if actor:
                    own=self.actor_public(actor);own.update(isPlayer=True,locationId=actor['location_id']);characters.append(own)
            news,chains=self._map_news(db,player['id'],places)
            locations=[{'id':p['id'],'name':p['name'],'position':p.get('position'),'bounds':p.get('bounds'),
                'focusBounds':p.get('focusBounds'),'kind':p.get('kind'),'status':p.get('status','visible')} for p in places.values() if p.get('status') not in ('deleted','hidden')]
            return {'schemaVersion':1,'active':True,'sessionId':state['sessionId'],'playerId':player['id'],
                'news':news,'characters':characters,'chains':chains,'locations':locations,'worldRevision':self.world_revision(db)}

    def public_map_context(self):
        with self.connect() as db:
            _,chains=self._map_news(db,None,self.map_places())
        return [{'title':c['title'],'state':c['state'],'previousEventIds':c['eventIds'][-6:],'placeIds':c['placeIds'][:12]}
            for c in sorted(chains,key=lambda c:c['updatedAt'],reverse=True) if c['state']=='ongoing'][:12]
