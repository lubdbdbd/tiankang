"""Reuse paid acceptance only when its code, world data and integration match."""
import argparse
import ast
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat

GATES={'game':'game-acceptance.json','runtime':'runtime-acceptance.json',
       'portrait':'portrait-acceptance/portrait-acceptance.json'}
PUBLIC_INPUTS={'data/map.json','data/buildings.json','character-presets.json'}
MAP_INPUTS={'map-preview.png','map-preview-display.png'}
EXCLUDED={'runtime/deploy-template.sh','runtime/acceptance_cache.py'}
PORTRAIT_EXCLUDED={'runtime/game_acceptance.py','runtime/game_runtime_acceptance.py','runtime/game_adjudication.py'}

def digest(path):return hashlib.sha256(path.read_bytes()).hexdigest()

def checked(path,strict=False):
    if path.is_symlink() or not path.is_file():raise ValueError('Expected regular acceptance input')
    if strict and path.stat().st_uid!=0:raise ValueError('Acceptance input must be root owned')
    return path

def model_dependency(path,name):
    """Exclude only deterministic presentation, accounting and storage recovery.

    Authorization, prompt/context construction, normal scheduling and mutation
    handling remain dependencies. These excluded paths require offline checks.
    """
    if name not in ('runtime/server.py','runtime/admin.py','runtime/game.py'):return digest(path)
    try:tree=ast.parse(path.read_text(encoding='utf-8'))
    except (SyntaxError,UnicodeError):return digest(path)
    class ModelInputs(ast.NodeTransformer):
        def visit_FunctionDef(self,node):
            if name=='runtime/server.py' and node.name=='admin_access_response':return None
            if name=='runtime/admin.py' and node.name=='usage_summary':return None
            return self.generic_visit(node)
        def visit_Dict(self,node):
            if name=='runtime/admin.py':
                pairs=[(k,v) for k,v in zip(node.keys,node.values) if not (
                    isinstance(k,ast.Str) and k.s=='usage' and isinstance(v,ast.Call)
                    and isinstance(v.func,ast.Attribute) and v.func.attr=='usage_summary')]
                node.keys=[k for k,v in pairs];node.values=[v for k,v in pairs]
            return self.generic_visit(node)
        def visit_Expr(self,node):
            if name=='runtime/server.py' and isinstance(node.value,ast.Call):
                call=node.value
                if isinstance(call.func,ast.Attribute) and call.func.attr=='admin_access_response':
                    return ast.parse("self.account_response(exc.status, {'error': str(exc)})").body[0]
            return self.generic_visit(node)
        def visit_If(self,node):
            if name=='runtime/game.py' and ast.dump(node.test)==ast.dump(ast.parse('isinstance(failure, sqlite3.OperationalError)',mode='eval').body):
                return None
            return self.generic_visit(node)
    tree=ModelInputs().visit(tree)
    return hashlib.sha256(ast.dump(tree,include_attributes=False).encode()).hexdigest()

def fingerprint(app,release,gate,strict=False,legacy=False):
    root=app/'releases'/release
    if not re.fullmatch(r'r[0-9]+-[a-f0-9]{16}',release) or root.is_symlink() or not root.is_dir():raise ValueError('Unexpected release')
    manifest=checked(root/'manifest.json',strict)
    value=json.loads(manifest.read_text(encoding='utf-8'));inputs={}
    for row in value['runtimeFiles']:
        name=row['path']
        if name in EXCLUDED:continue
        if gate=='game' and name=='runtime/game_runtime_acceptance.py':continue
        if gate=='portrait' and (name.startswith('runtime/agent-runtime/') or name in PORTRAIT_EXCLUDED):continue
        if name.startswith('/') or '..' in Path(name).parts:raise ValueError('Unsafe manifest path')
        path=checked(root/name,strict)
        if digest(path)!=row['sha256'] or path.stat().st_size!=row['bytes']:raise ValueError('Runtime input checksum mismatch')
        inputs[name]=row['sha256'] if legacy else model_dependency(path,name)
    for row in value['files']:
        if row['path'] not in PUBLIC_INPUTS | (MAP_INPUTS if gate!='portrait' else set()):continue
        path=checked(root/'public'/row['path'],strict)
        if digest(path)!=row['sha256']:raise ValueError('World input checksum mismatch')
        inputs['public/'+row['path']]=row['sha256']
    if not inputs:raise ValueError('Missing acceptance dependencies')
    config_names=[] if gate=='portrait' else ['model.env']
    config_times=[]
    for name in config_names:
        path=app/'private'/name
        if path.exists():
            checked(path,strict);inputs['integration/'+name]=digest(path);config_times.append(path.stat().st_mtime)
    if gate=='portrait':
        for name in ('image-browser-runtime.env','portrait-runtime-lock.json'):
            path=app/'deps'/name
            if path.exists():checked(path,strict);inputs['dependency/'+name]=digest(path)
    return hashlib.sha256(json.dumps(inputs,sort_keys=True,separators=(',',':')).encode()).hexdigest(),config_times

def valid_proof(value,gate):
    if gate=='portrait':
        return (value.get('passed') is True and value.get('mode')=='L' and value.get('format')=='PNG'
                and value.get('completedJobReused') is True and value.get('anonymousStatus')==401
                and value.get('unrelatedUserStatus')==404 and value.get('authorizedStatus')==200
                and value.get('gameStarted') is False and value.get('worldAdvanceCalls')==0)
    if value.get('ok') is not True or value.get('isolatedWorld') is not True:return False
    if gate=='runtime':return len(value.get('checks',[]))==3 and all(row.get('passed') is True for row in value['checks'])
    return bool(value.get('automaticReset') and value.get('multipleSessions') and value.get('collectiveRecruitment'))

def reuse(app,release,gate,strict=False):
    if gate not in GATES:raise ValueError('Unknown acceptance gate')
    expected,config_times=fingerprint(app,release,gate,strict)
    state=app/'deployment-state'
    if state.is_symlink():raise ValueError('Symlinked acceptance state')
    folders=sorted((p for p in state.iterdir() if p.is_dir() and not p.is_symlink()),
                   key=lambda p:p.stat().st_mtime,reverse=True)
    for folder in folders:
        source=folder/GATES[gate]
        try:
            checked(source,strict)
            if strict and stat.S_IMODE(source.stat().st_mode)&0o077:continue
            value=json.loads(source.read_text(encoding='utf-8'))
            if not valid_proof(value,gate):continue
            source_key,_=fingerprint(app,folder.name,gate,strict)
            if source_key!=expected:continue
            prior=value.get('verification',{})
            if prior:
                source_fingerprint=source_key if prior.get('schemaVersion',1)>=2 else fingerprint(app,folder.name,gate,strict,legacy=True)[0]
                if prior.get('fingerprint')!=source_fingerprint:continue
            elif any(timestamp>source.stat().st_mtime for timestamp in config_times):continue
            if gate=='portrait':
                image=checked(source.parent/'portrait.png',strict)
                if digest(image)!=value.get('sha256') or image.stat().st_size!=value.get('bytes'):continue
            target=state/release/GATES[gate]
            if target.is_symlink() or target.parent.is_symlink():raise ValueError('Symlinked acceptance destination')
            target.parent.mkdir(parents=True,exist_ok=True);target.parent.chmod(0o700)
            if source!=target:
                value['verification']={'schemaVersion':2,'fingerprint':expected,'reused':True,
                    'sourceRelease':folder.name,'sourceProofSha256':digest(source),'invocationCostCny':0}
                temporary=target.with_name('.'+target.name+'.'+str(os.getpid()))
                with temporary.open('x',encoding='utf-8') as handle:json.dump(value,handle,ensure_ascii=True,indent=2)
                temporary.chmod(0o600);os.replace(str(temporary),str(target))
                if gate=='portrait':
                    destination=target.parent/'portrait.png'
                    if destination.is_symlink():raise ValueError('Symlinked portrait destination')
                    shutil.copyfile(str(image),str(destination));destination.chmod(0o600)
            return {'reused':True,'gate':gate,'sourceRelease':folder.name,'fingerprint':expected,'invocationCostCny':0}
        except (OSError,ValueError,KeyError,TypeError):continue
    return {'reused':False,'gate':gate,'fingerprint':expected}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app',type=Path,default=Path('/opt/tiankang-map'))
    parser.add_argument('--release',required=True);parser.add_argument('--gate',choices=sorted(GATES),required=True)
    args=parser.parse_args()
    if os.geteuid()!=0 or args.app!=Path('/opt/tiankang-map') or not (args.app/'.managed-by-tiankang-map').is_file():raise SystemExit('Use the existing owned application under root')
    value=reuse(args.app,args.release,args.gate,True);print(json.dumps(value))
    raise SystemExit(0 if value['reused'] else 3)

if __name__=='__main__':main()
