"""Venue pools, sourced dialogue, round isolation and persistent persona reuse."""
from concurrent.futures import ThreadPoolExecutor
import copy
import hashlib
import json
from pathlib import Path
import secrets
import sqlite3
import sys
import unittest

SITE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(SITE))
from auth import AccountError
from characters import CharacterStore
from game import GameStore, GameService
from game_runner import ModelRunError
from game_recruitment import RECRUITMENT_PLACES
from npc_library import NpcLibrary, suitability, public_profile
import test_game as fixtures


class RecruitmentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):fixtures.GameTests.setUpClass.__func__(cls)
    @classmethod
    def tearDownClass(cls):fixtures.GameTests.tearDownClass.__func__(cls)
    tearDown=fixtures.GameTests.tearDown
    budget=fixtures.GameTests.budget
    task=fixtures.GameTests.task
    count=fixtures.GameTests.count
    drain=fixtures.GameTests.drain

    def setUp(self):
        fixtures.GameTests.setUp(self)
        places=json.loads(self.places.read_text(encoding='utf-8'))
        places['buildings'] += [{'id':key,'name':value['name'],'kind':'building','section':'区','status':'visible','description':value['scene']} for key,value in RECRUITMENT_PLACES.items()]
        path=Path(self.temp.name)/'places.json';path.write_text(json.dumps(places),encoding='utf-8')
        self.store.characters=CharacterStore(self.accounts,self.catalogue,path)
        self.store.npc_library=NpcLibrary(Path(self.temp.name)/'library.sqlite3')
        self.budget()
        self.accept=False;self.reply='我先听听您有什么打算。';self.sequence=0

    def model(self,role,actor,task,context,history):
        phase=task['phase']
        if phase not in ('candidate_generate','recruitment_review','npc_direct'):
            return fixtures.GameTests.model(self,role,actor,task,context,history)
        self.calls.append((role,actor,copy.deepcopy(task),copy.deepcopy(context),copy.deepcopy(history)))
        if phase=='candidate_generate':
            self.sequence+=1;kind={'tk-012':'学生','tk-065':'木工','tk-050':'流浪者'}[context['place']['id']]
            output={'name':kind+str(self.sequence),'description':kind+'，二十二岁，谨慎，善于观察。隐秘动机：希望攒钱回家。',
                'title':kind,'background':'独自来城谋生。','skills':['观察','记录'],'aspiration':'想有一份稳定的工作。'}
        elif phase=='npc_direct':output={'kind':'chat','message':self.reply}
        else:
            output={'accepted':self.accept,'reason':'根据双方实际对话核对。','invitationMessageId':next((r['id'] for r in context['dialogue'] if r['speaker']=='player'),None) if self.accept else None,
                'acceptanceMessageId':context['currentReplyId'] if self.accept else None}
        return {'output':output,'usage':{'inputTokens':50,'outputTokens':20,'costCny':.01},'model':'recruitment-fixture'}

    def visit(self,place='tk-012',user=None):
        return self.store.visit_recruitment_hall(user or self.a,{'placeId':place,'requestId':secrets.token_hex(16)})
    def hall(self,place='tk-012',user=None):return self.store.recruitment_hall(user or self.a,place)
    def ids(self,place='tk-012',user=None):return [s['candidate']['id'] for s in self.hall(place,user)['slots'] if s['state']=='ready']
    def fill(self,place='tk-012'):
        self.visit(place);self.drain(20);self.assertEqual(len(self.ids(place)),4);return self.ids(place)
    def send(self,target,text='请跟我做事，成为我的手下。',user=None):
        return self.store.direct_message(user or self.a,{'actorId':target,'text':text,'requestId':secrets.token_hex(16)})
    def seed_person(self,index,place='tk-012',photo=None):
        return self.store.npc_library.remember({'id':'npc-old-'+str(index),'name':'旧人物'+str(index),'description':'学生，二十三岁，有独立经历，秘密只在完整档案中。','profile_title':'学生'},'older-test-game',
            {'title':'学生','background':'在城中求学。','skills':['抄写'],'aspiration':'想挣学费。'},[place],photo,'verified-browser')

    def test_read_does_not_generate_and_four_slots_are_shared_and_stable(self):
        self.assertEqual(self.hall()['slots'],[]);self.assertEqual(self.calls,[])
        before=self.fill();calls=len(self.calls)
        for _ in range(3):self.visit();self.hall()
        self.visit(user=self.b)
        self.assertEqual(before,self.ids());self.assertEqual(before,self.ids(user=self.b));self.assertEqual(calls,len(self.calls))
        public=json.dumps(self.hall(),ensure_ascii=False)
        self.assertNotIn('隐秘动机',public);self.assertNotIn('description',public)
        self.assertNotIn(before[0],{c['id'] for c in self.store.contacts(self.a)['contacts']})
        self.assertEqual(self.store.conversation(self.a,before[0])['messages'],[])

    def test_three_places_generate_different_kinds_and_sources(self):
        for place in RECRUITMENT_PLACES:self.fill(place)
        self.assertEqual(len({i for place in RECRUITMENT_PLACES for i in self.ids(place)}),12)
        generation=[call for call in self.calls if call[2]['phase']=='candidate_generate']
        self.assertEqual(len(generation),12)
        self.assertIn('高级酒吧',next(c[3]['place']['description'] for c in generation if c[3]['place']['id']=='tk-012'))
        with self.store.npc_library.connect() as db:self.assertEqual(db.execute('SELECT COUNT(*) FROM personas').fetchone()[0],12)

    def test_library_first_no_model_no_old_acquaintance_and_portrait_reused(self):
        photo=b'persisted-black-white-photo'
        for i in range(5):self.seed_person(i,photo=photo if i==0 else None)
        self.visit();ids=self.ids();self.assertEqual(len(ids),4);self.assertEqual(self.calls,[])
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM acquaintances WHERE actor_id IN ('+','.join('?' for _ in ids)+')',ids).fetchone()[0],0)
            row=db.execute("SELECT photo,sha256,state FROM npc_portrait_jobs WHERE actor_id=?",(ids[0],)).fetchone()
            self.assertEqual(bytes(row['photo']),photo);self.assertEqual(row['sha256'],hashlib.sha256(photo).hexdigest());self.assertEqual(row['state'],'ready')
            self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks WHERE kind='recruitment_generation'").fetchone()[0],0)

    def test_only_dialogue_agreement_recruits_and_exactly_one_replacement(self):
        before=self.fill();target=before[1]
        self.send(target,'您好。');self.drain(12)
        self.assertEqual(before,self.ids());self.assertEqual(self.hall()['recruited'],[])
        self.assertFalse(any(c[2]['phase']=='recruitment_review' for c in self.calls))
        self.send(target);self.drain(12)
        self.assertEqual(before,self.ids());self.assertEqual(self.hall()['recruited'],[])
        self.accept=True;self.reply='我愿意跟您做事，从今天起听您安排。'
        self.send(target,'前面说的邀请，现在能答应吗？');self.drain(20)
        after=self.ids();self.assertEqual(len(after),4);self.assertEqual(set(before)-set(after),{target})
        self.assertEqual(len(set(after)-set(before)),1);self.assertEqual([c['id'] for c in self.hall()['recruited']],[target])
        with self.store.connect() as db:
            relation=next(r for r in self.store.relationship_context(db,'tkc-a') if r['targetActorId']==target)
            self.assertIn('下属',relation['relationships'])
            self.assertEqual(db.execute('SELECT COUNT(*) FROM events WHERE summary LIKE ?',('%答应成为其手下%',)).fetchone()[0],1)
        self.assertEqual(self.hall(user=self.b)['recruited'],[])

    def test_concurrent_open_does_not_duplicate_four_slots(self):
        for i in range(8):self.seed_person(i)
        with ThreadPoolExecutor(max_workers=6) as pool:list(pool.map(lambda _:self.visit(),range(6)))
        self.assertEqual(len(self.ids()),4)
        with self.store.connect() as db:self.assertEqual(db.execute('SELECT COUNT(*) FROM recruitment_candidates').fetchone()[0],4)
        self.assertEqual(self.calls,[])

    def test_retry_recovers_already_paid_persona_without_another_model_call(self):
        self.visit()
        original=self.service.run_agent
        def failed(role,actor,task,context,history):
            if task['phase']!='candidate_generate':return original(role,actor,task,context,history)
            response=self.model(role,actor,task,context,history)
            output=dict(response['output'],id='')
            trace={'events':[{'type':'assistant/message','data':{'message':{'content':[
                {'type':'tool-call','name':'submit_proposal','arguments':json.dumps({'output':output})}]}}}]}
            raise ModelRunError('old empty metadata',response['usage'],code='INVALID_OUTPUT',trace=trace)
        self.service.run_agent=failed
        self.drain(12)
        self.assertEqual(len(self.calls),4)
        self.assertEqual(len(self.ids()),0)
        self.visit()
        self.assertEqual(len(self.ids()),4)
        self.assertEqual(len(self.calls),4)
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM model_calls WHERE state='failed' AND cost>0").fetchone()[0],4)

    def test_game_end_retains_library_and_next_round_reuses_without_relationships(self):
        before=self.fill();self.accept=True;self.reply='我同意成为您的手下。';self.send(before[0]);self.drain(20)
        with self.store.npc_library.connect() as db:total=db.execute('SELECT COUNT(*) FROM personas').fetchone()[0]
        self.assertEqual(total,5)
        self.store.end_game(self.owner,{'requestId':secrets.token_hex(16)})
        with self.store.connect() as db:self.assertEqual(db.execute('SELECT COUNT(*) FROM recruitment_candidates').fetchone()[0],0)
        self.store.start_game(self.owner,{'requestId':secrets.token_hex(16)});self.store.join(self.a,{'characterId':'tkc-a','requestId':secrets.token_hex(16)})
        self.calls.clear();self.visit();self.assertEqual(len(self.ids()),4);self.assertEqual(self.calls,[])
        self.assertFalse(set(before)&set(self.ids()));self.assertEqual(self.hall()['recruited'],[])
        for identity in self.ids():self.assertEqual(self.store.conversation(self.a,identity)['messages'],[])

    def test_archive_import_recovers_people_after_end(self):
        self.fill();self.store.end_game(self.owner,{'requestId':secrets.token_hex(16)})
        recovered=NpcLibrary(Path(self.temp.name)/'recovered.sqlite3');recovered.import_database(self.store.path)
        with recovered.connect() as db:self.assertEqual(db.execute('SELECT COUNT(*) FROM personas').fetchone()[0],4)

    def test_invalid_place_and_unstarted_and_paused_do_not_generate(self):
        with self.assertRaises(AccountError):self.visit('tk-001')
        self.store.pause_game(self.owner,{'requestId':secrets.token_hex(16)})
        with self.assertRaises(AccountError):self.visit()
        self.store.end_game(self.owner,{'requestId':secrets.token_hex(16)})
        with self.assertRaises(AccountError):self.visit()
        self.assertEqual(self.calls,[])

    def test_library_deduplicates_and_keeps_persona_without_current_round_memory(self):
        first=self.seed_person(0);second=self.seed_person(0)
        self.assertEqual(first,second)
        exported=Path(self.temp.name)/'seed.sqlite3';self.store.npc_library.export_database(exported)
        restored=NpcLibrary(Path(self.temp.name)/'restored.sqlite3');restored.import_database(exported)
        person=restored.find('tk-012',set());self.assertEqual(person['id'],first)
        self.assertNotIn('memories',person);self.assertNotIn('recruited_by',person)

    def test_reuse_classification_excludes_school_staff_with_student_mentions(self):
        self.assertNotIn('tk-012',suitability({'name':'沈某','title':'学生','description':'百合女校校长，掌校多年，负责管理在校学生。'}))
        self.assertIn('tk-012',suitability({'name':'何某','title':'学生','description':'二十二岁学生，父亲是教授，在城中求学。'}))
        self.assertNotIn('tk-065',suitability({'title':'失业抄写员，公园帐篷住客','description':'曾在劳务市场找工作，现在住在帐篷里。'}))
        self.assertIn('tk-050',suitability({'title':'樱文公园北围栏边的缝补妇人','description':'女，三十岁，靠缝补衣物谋生。'}))

    def test_legacy_public_card_recovers_occupation_without_private_motives(self):
        p=public_profile({'description':'旧货市场一带的招工把头，私下盘算吞掉同行。'},{'title':'待工者','background':'','skills':[],'aspiration':''})
        self.assertEqual(p['title'],'招工把头');self.assertEqual(p['background'],'旧货市场一带的招工把头')
        self.assertNotIn('盘算',json.dumps(p,ensure_ascii=False))
        self.assertEqual(public_profile({'description':'替人张罗脚夫的工头，熟悉行情。'},{'title':'待工者','background':''})['title'],'工头')


if __name__=='__main__':unittest.main()
