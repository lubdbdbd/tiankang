"""Map projections preserve player knowledge, public causality and lifecycle."""
import copy
import json
import unittest

import test_game as fixture
from auth import AccountError
from game import packed
from game_map import validate_map_context


class MapProjectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):fixture.GameTests.setUpClass.__func__(cls)
    @classmethod
    def tearDownClass(cls):fixture.GameTests.tearDownClass.__func__(cls)
    setUp=fixture.GameTests.setUp
    tearDown=fixture.GameTests.tearDown
    model=fixture.GameTests.model
    budget=fixture.GameTests.budget
    command=fixture.GameTests.command
    task=fixture.GameTests.task
    drain=fixture.GameTests.drain
    count=fixture.GameTests.count

    def publish(self,identity,*,places=None,previous=None,state='ongoing',major=False,visibility='public',participants=None,body='甲地发生公开事件。',summary='不可见的乙地私密目标'):
        annotation={'placeIds':places or [],'chain':None if previous is None else {'title':'修缮事件','state':state,'previousEventIds':previous},'impact':{'level':'major' if major else 'normal','reason':'甲地的损坏已改变公共通行。' if major else ''}}
        observation={'summary':body,'evidence':'在场市民的公开见闻。','map':annotation}
        with self.store.connect() as db:
            when=1000+db.execute('SELECT COUNT(*) FROM events').fetchone()[0]
            db.execute('INSERT INTO events(id,task_id,actor_id,summary,visibility,participants,related,mutations,world_revision,created_at,public_observation) VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                (identity,'task-'+identity,'tkc-a',summary,visibility,packed(participants or []),'[]','[]',1,when,packed(observation)))
            db.execute('INSERT INTO news(event_id,title,body,visibility,participants,created_at) VALUES (?,?,?,?,?,?)',(identity,identity,body,visibility,packed(participants or []),when))
        return observation

    def test_read_has_no_awakening_and_only_known_observed_locations(self):
        with self.store.connect() as db:
            db.execute("INSERT INTO actors(id,name,description,active,location_id,observed_location_id) VALUES ('unknown','陌生人','私密设定',1,'tk-001','tk-002')")
            db.execute("UPDATE actors SET location_id='tk-002',observed_location_id='tk-001' WHERE id='tkc-npc'")
            before=db.execute('SELECT COUNT(*) FROM actors').fetchone()[0]
        scene=self.store.map_scene(self.a)
        self.assertTrue(scene['active'])
        self.assertEqual({c['id'] for c in scene['characters']},{'tkc-a','tkc-b','tkc-npc'})
        self.assertEqual(next(c for c in scene['characters'] if c['id']=='tkc-npc')['locationId'],'tk-001')
        self.assertNotIn('私密设定',packed(scene))
        with self.store.connect() as db:self.assertEqual(db.execute('SELECT COUNT(*) FROM actors').fetchone()[0],before)
        self.assertEqual(self.calls,[])

    def test_map_coordinates_follow_the_versioned_catalogue_projection(self):
        document={'schemaVersion':1,'revision':100,'buildings':[{'id':'tk-001','name':'甲地','kind':'building','position':{'x':120,'y':220},'bounds':[100,200,140,240]},
            {'id':'tk-002','name':'乙地','kind':'building','position':{'x':450,'y':550},'bounds':[400,500,500,600]}]}
        old=self.characters.places_provider
        self.characters.places_provider=lambda:copy.deepcopy(document)
        self.addCleanup(setattr,self.characters,'places_provider',old)
        self.publish('positioned',places=['tk-001'])
        scene=self.store.map_scene(self.a)
        self.assertEqual(scene['locations'][0]['position'],{'x':120,'y':220})
        document['revision']+=1;document['buildings'][0]['position']['x']=180
        self.assertEqual(self.store.map_scene(self.a)['locations'][0]['position']['x'],180)

    def test_administrator_game_view_has_same_knowledge_boundary(self):
        with self.store.connect() as db:
            db.execute("UPDATE players SET user_id=? WHERE actor_id='tkc-a'",(self.owner['id'],))
            db.execute("INSERT INTO actors(id,name,description,active) VALUES ('unknown','陌生人','私密设定',1)")
        self.publish('private-news',visibility='private',participants=['unknown'])
        scene=self.store.map_scene(self.owner)
        self.assertNotIn('unknown',{c['id'] for c in scene['characters']})
        self.assertEqual(scene['news'],[])
        self.assertEqual({c['id'] for c in self.store.bootstrap(self.owner)['characters']},{'tkc-a','tkc-b','tkc-npc'})

    def test_unbound_and_ended_games_clear_all_dynamic_data(self):
        self.assertFalse(self.store.map_scene(self.owner)['active'])
        self.publish('visible',places=['tk-001'])
        self.assertEqual(len(self.store.map_scene(self.a)['news']),1)
        # Use the lifecycle API so archival and new session state are exercised.
        self.store.end_game(self.owner,{'requestId':'map-end-fixture-0001'})
        self.assertFalse(self.store.map_scene(self.a)['active'])
        self.assertEqual(self.store.map_scene(self.a)['characters'],[])

    def test_public_chain_connects_across_places_and_closure_updates_all_members(self):
        self.publish('first',places=['tk-001'],previous=[])
        self.publish('second',places=['tk-002'],previous=['first'])
        self.publish('severe',places=['tk-002'],major=True)
        scene=self.store.map_scene(self.a)
        self.assertEqual([n['category'] for n in scene['news']],['ongoing','ongoing','major'])
        self.assertEqual(scene['chains'][0]['eventIds'],['first','second'])
        self.assertEqual(scene['chains'][0]['placeIds'],['tk-001','tk-002'])
        self.assertEqual(scene['news'][1]['chain']['index'],2)
        self.publish('closed',places=['tk-001'],previous=['second'],state='ended')
        scene=self.store.map_scene(self.a)
        self.assertEqual([n['category'] for n in scene['news']],['recent','recent','major','recent'])
        self.assertEqual(scene['chains'][0]['state'],'ended')
        self.assertEqual(self.store.public_map_context(),[])

    def test_locations_use_explicit_public_places_without_private_inference(self):
        self.publish('unlocated',places=[],body='尚未明确事发地点。')
        self.publish('public-place',places=['tk-001'])
        scene=self.store.map_scene(self.a)
        self.assertEqual(scene['news'][0]['scope'],'unlocated')
        self.assertEqual(scene['news'][0]['placeIds'],[])
        self.assertEqual(scene['news'][1]['placeIds'],['tk-001'])
        self.assertNotIn('不可见',packed(scene))

    def test_director_context_contains_only_public_chains(self):
        self.publish('public',places=['tk-001'],previous=[])
        self.publish('private',places=['tk-002'],previous=[],visibility='private',participants=['tkc-a'])
        context=self.store.public_map_context()
        self.assertEqual(len(context),1)
        self.assertEqual(context[0]['previousEventIds'],['public'])
        self.assertEqual(len(self.store.map_scene(self.a)['news']),2)
        self.assertEqual(len(self.store.map_scene(self.b)['news']),1)

    def test_reviewed_metadata_survives_engine_publication(self):
        self.budget();base=self.model
        annotation={'placeIds':['tk-001'],'chain':{'title':'公开走访','state':'ongoing','previousEventIds':[]},'impact':{'level':'normal','reason':''}}
        def run(role,actor,task,context,history):
            result=base(role,actor,task,context,history)
            if task['phase']=='action_review':
                self.assertEqual(task['newsMapVersion'],1)
                self.assertIn('publicMapThreads',context)
                result['output']['publicObservation']={'summary':'人物甲到甲地走访。','evidence':'甲地市民在场目睹。','map':copy.deepcopy(annotation)}
            return result
        self.service.run_agent=run
        task=self.command('走访公开场所')
        self.drain(20)
        self.assertEqual(self.task(task['id'])['state'],'completed')
        scene=self.store.map_scene(self.a)
        self.assertEqual(scene['news'][0]['placeIds'],['tk-001'])
        self.assertEqual(scene['news'][0]['category'],'ongoing')
        with self.store.connect() as db:
            event=db.execute('SELECT public_observation FROM events WHERE task_id=?',(task['id'],)).fetchone()
        self.assertEqual(json.loads(event[0])['map'],annotation)


class MapAnnotationValidationTests(unittest.TestCase):
    def test_references_and_fields_are_bounded_before_database_writes(self):
        base={'placeIds':['tk-001'],'chain':{'title':'公开事件','state':'ongoing','previousEventIds':['event-1']},'impact':{'level':'normal','reason':''}}
        self.assertEqual(validate_map_context(base,{'tk-001'},{'event-1'}),base)
        invalid=[]
        for field,value in [('placeIds',[{}]),('placeIds',['unknown']),('placeIds',['tk-001','tk-001']),('chain',{'title':'x','state':'unknown','previousEventIds':[]}),('impact',{'level':'major','reason':''})]:
            bad=copy.deepcopy(base);bad[field]=value;invalid.append(bad)
        bad=copy.deepcopy(base);bad['chain']['previousEventIds']=[{}];invalid.append(bad)
        bad=copy.deepcopy(base);bad['chain']['previousEventIds']=['private-event'];invalid.append(bad)
        for bad in invalid:
            with self.subTest(bad=bad),self.assertRaises(AccountError):validate_map_context(bad,{'tk-001'},{'event-1'})


if __name__=='__main__':unittest.main()
