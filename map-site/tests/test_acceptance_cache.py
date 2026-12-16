"""Paid evidence may be reused only for the same tested dependencies."""
import copy
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'deploy'))
from acceptance_cache import fingerprint,reuse,model_dependency

class AcceptanceCacheTests(unittest.TestCase):
    def test_followup_only_excludes_the_three_offline_paths_from_paid_dependencies(self):
        # Exercise the excluded paths directly. A historical release comparison
        # would incorrectly reject intentional changes to prompts or guards.
        sources={
            'server.py':"def admin_access_response():\n    return 'OFFLINE'\ndef handler():\n    return 'MODEL'\n",
            'admin.py':"def usage_summary():\n    return 'OFFLINE'\ndef context():\n    return 'MODEL'\n",
            'game.py':"def recovery():\n    if isinstance(failure, sqlite3.OperationalError):\n        return 'OFFLINE'\n    return 'MODEL'\n",
        }
        for name,source in sources.items():
            baseline=Path(self.temp.name)/name
            changed=Path(self.temp.name)/('changed-'+name)
            baseline.write_text(source,encoding='utf-8')
            changed.write_text(source.replace('OFFLINE','different recovery or presentation'),encoding='utf-8')
            self.assertEqual(model_dependency(baseline,'runtime/'+name),model_dependency(changed,'runtime/'+name),name)
            changed.write_text(source.replace('MODEL','new model behavior'),encoding='utf-8')
            self.assertNotEqual(model_dependency(baseline,'runtime/'+name),model_dependency(changed,'runtime/'+name),name)

    def test_legacy_cached_proof_is_verified_against_its_original_full_fingerprint(self):
        old_key=fingerprint(self.app,self.old,'game',legacy=True)[0]
        self.evidence(value=dict(self.proof,verification={'schemaVersion':1,'fingerprint':old_key}))
        self.assertTrue(reuse(self.app,self.new,'game')['reused'])
        value=json.loads((self.app/'deployment-state'/self.new/'game-acceptance.json').read_text())
        self.assertEqual(value['verification']['schemaVersion'],2)

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.app=Path(self.temp.name);(self.app/'deployment-state').mkdir();(self.app/'private').mkdir()
        (self.app/'private/model.env').write_text('DEEPSEEK_API_KEY=fake-test-key')
        self.old='r3-'+'a'*16;self.new='r3-'+'b'*16
        self.files={'runtime/server.py':b'server','runtime/game.py':b'engine',
            'runtime/game_adjudication.py':b'qualitative cost comparison',
            'runtime/game_acceptance.py':b'text test','runtime/game_runtime_acceptance.py':b'runtime test',
            'runtime/game_portraits.py':b'photo code','runtime/game_portrait_acceptance.py':b'photo test',
            'runtime/agent-runtime/bridge.mjs':b'agent','runtime/deploy-template.sh':b'deploy'}
        self.release(self.old);self.release(self.new)
        self.proof={'ok':True,'isolatedWorld':True,'automaticReset':True,'multipleSessions':True,
                    'collectiveRecruitment':{'passed':True},'costCny':.3,
                    'checks':[{'passed':True} for _ in range(3)]}

    def release(self,name,changes=None):
        root=self.app/'releases'/name;runtime=[];public=[]
        for path,body in dict(self.files,**(changes or {})).items():
            target=root/path;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(body)
            runtime.append({'path':path,'bytes':len(body),'sha256':hashlib.sha256(body).hexdigest()})
        for name,body in {'data/map.json':b'{}','data/buildings.json':b'{}','character-presets.json':b'{}','map-preview.png':b'original map mask','play.html':b'UI'}.items():
            target=root/'public'/name;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(body)
            public.append({'path':name,'bytes':len(body),'sha256':hashlib.sha256(body).hexdigest()})
        (root/'manifest.json').write_text(json.dumps({'files':public,'runtimeFiles':runtime}))
        (self.app/'deployment-state'/root.name).mkdir(exist_ok=True)

    def evidence(self,gate='game',value=None):
        name={'game':'game-acceptance.json','runtime':'runtime-acceptance.json','portrait':'portrait-acceptance/portrait-acceptance.json'}[gate]
        path=self.app/'deployment-state'/self.old/name;path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(value if value is not None else self.proof));path.chmod(0o600)
        return path

    def test_ui_only_changes_reuse_exact_backend_evidence_without_charging_again(self):
        source=self.evidence();before=source.read_bytes()
        (self.app/'releases'/self.new/'public/play.html').write_bytes(b'new UI')
        out=reuse(self.app,self.new,'game');self.assertTrue(out['reused']);self.assertEqual(out['invocationCostCny'],0)
        value=json.loads((self.app/'deployment-state'/self.new/'game-acceptance.json').read_text())
        self.assertEqual(value['verification']['sourceProofSha256'],hashlib.sha256(before).hexdigest())
        self.assertEqual(source.read_bytes(),before)

    def test_changed_engine_or_skill_requires_a_new_live_check(self):
        self.evidence();self.release(self.new,{'runtime/agent-runtime/bridge.mjs':b'changed agent'})
        self.assertFalse(reuse(self.app,self.new,'game')['reused'])
        self.assertFalse(reuse(self.app,self.new,'runtime')['reused'])

    def test_tampered_dependency_does_not_inherit_a_passing_result(self):
        self.evidence();(self.app/'releases'/self.new/'runtime/game.py').write_bytes(b'tampered')
        with self.assertRaisesRegex(ValueError,'checksum'):reuse(self.app,self.new,'game')

    def test_failed_or_incomplete_proof_cannot_be_reused(self):
        for change in ({'ok':False},{'isolatedWorld':False},{'automaticReset':False}):
            self.evidence(value=dict(self.proof,**change));self.assertFalse(reuse(self.app,self.new,'game')['reused'])
        self.evidence('runtime',dict(self.proof,checks=[{'passed':False}]*3))
        self.assertFalse(reuse(self.app,self.new,'runtime')['reused'])

    def test_rotated_integration_invalidates_legacy_evidence(self):
        source=self.evidence();config=self.app/'private/model.env'
        os.utime(config,(source.stat().st_mtime+5,source.stat().st_mtime+5))
        self.assertFalse(reuse(self.app,self.new,'game')['reused'])

    def test_cached_fingerprint_cannot_be_carried_to_another_configuration(self):
        self.evidence(value=dict(self.proof,verification={'fingerprint':'wrong'}))
        self.assertFalse(reuse(self.app,self.new,'game')['reused'])

    def test_missing_checks_do_not_satisfy_runtime_acceptance(self):
        self.evidence('runtime',dict(self.proof,checks=[{'passed':True}]))
        self.assertFalse(reuse(self.app,self.new,'runtime')['reused'])

    def test_image_is_reused_when_only_text_model_code_changed(self):
        image=b'verified PNG';value={'passed':True,'mode':'L','format':'PNG','completedJobReused':True,
            'anonymousStatus':401,'unrelatedUserStatus':404,'authorizedStatus':200,'gameStarted':False,
            'worldAdvanceCalls':0,'sha256':hashlib.sha256(image).hexdigest(),'bytes':len(image)}
        proof=self.evidence('portrait',value);(proof.parent/'portrait.png').write_bytes(image)
        self.release(self.new,{'runtime/agent-runtime/bridge.mjs':b'new text model policy'})
        self.assertTrue(reuse(self.app,self.new,'portrait')['reused'])
        self.assertEqual((self.app/'deployment-state'/self.new/'portrait-acceptance/portrait.png').read_bytes(),image)

    def test_image_bytes_and_world_data_are_required_to_match(self):
        image=b'photo';value={'passed':True,'mode':'L','format':'PNG','completedJobReused':True,
            'anonymousStatus':401,'unrelatedUserStatus':404,'authorizedStatus':200,'gameStarted':False,
            'worldAdvanceCalls':0,'sha256':'wrong','bytes':len(image)}
        proof=self.evidence('portrait',value);(proof.parent/'portrait.png').write_bytes(image)
        self.assertFalse(reuse(self.app,self.new,'portrait')['reused'])
        self.evidence();(self.app/'releases'/self.new/'public/data/map.json').write_bytes(b'{"changed":true}')
        with self.assertRaisesRegex(ValueError,'World input'):reuse(self.app,self.new,'game')

    def test_cost_comparison_changes_retest_the_game_without_buying_another_photo(self):
        image=b'verified PNG';value={'passed':True,'mode':'L','format':'PNG','completedJobReused':True,
            'anonymousStatus':401,'unrelatedUserStatus':404,'authorizedStatus':200,'gameStarted':False,
            'worldAdvanceCalls':0,'sha256':hashlib.sha256(image).hexdigest(),'bytes':len(image)}
        proof=self.evidence('portrait',value);(proof.parent/'portrait.png').write_bytes(image)
        self.evidence('game')
        self.release(self.new,{'runtime/game_adjudication.py':b'equivalent time and effort comparison'})
        self.assertTrue(reuse(self.app,self.new,'portrait')['reused'])
        self.assertFalse(reuse(self.app,self.new,'game')['reused'])
        self.release(self.new,{'runtime/game_portraits.py':b'changed portrait behavior'})
        self.assertNotEqual(fingerprint(self.app,self.old,'portrait'),fingerprint(self.app,self.new,'portrait'))

    def test_install_hook_changes_do_not_invalidate_world_acceptance(self):
        self.evidence();self.release(self.new,{'runtime/deploy-template.sh':b'new deploy hook'})
        self.assertTrue(reuse(self.app,self.new,'game')['reused'])

    def test_runtime_check_changes_do_not_repeat_the_completed_game_check(self):
        self.evidence('game');self.evidence('runtime')
        self.release(self.new,{'runtime/game_runtime_acceptance.py':b'bounded partial feedback check'})
        self.assertTrue(reuse(self.app,self.new,'game')['reused'])
        self.assertFalse(reuse(self.app,self.new,'runtime')['reused'])

    def test_changed_raster_mask_cannot_reuse_game_acceptance(self):
        self.evidence();(self.app/'releases'/self.new/'public/map-preview.png').write_bytes(b'changed mask')
        with self.assertRaisesRegex(ValueError,'World input'):reuse(self.app,self.new,'game')

if __name__=='__main__':unittest.main()
