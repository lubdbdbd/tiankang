"""Immutable PSD vector geometry and bounded, versioned administrator patches."""
import copy
import json
import math
from pathlib import Path
import re

from auth import AccountError

_CACHE={}
_NUMBER=r'[-+]?(?:\d*\.\d+|\d+\.?\d*)(?:[eE][-+]?\d+)?'
_TOKEN=re.compile(r'[MmLlHhVvCcSsQqTtAaZz]|'+_NUMBER)

def valid_path(value):
    if not isinstance(value,str) or not value or len(value)>2000000:
        raise AccountError('矢量路径无效。')
    tokens=_TOKEN.findall(value)
    if re.sub(r'[\s,]','',_TOKEN.sub('',value)) or not tokens or tokens[0] not in ('M','m'):
        raise AccountError('矢量路径无效。')
    arity={'M':2,'L':2,'H':1,'V':1,'C':6,'S':4,'Q':4,'T':2,'A':7,'Z':0}
    command=None;count=0
    for token in tokens:
        if len(token)==1 and token.upper() in arity:
            if command and (count%arity[command] if arity[command] else count):raise AccountError('矢量路径坐标不完整。')
            if command and arity[command] and not count:raise AccountError('矢量路径坐标不完整。')
            command=token.upper();count=0
        else:
            if not command or not arity[command]:raise AccountError('矢量路径无效。')
            n=float(token)
            if not math.isfinite(n) or abs(n)>1000000:raise AccountError('矢量路径坐标无效。')
            count+=1
    if command and arity[command] and (not count or count%arity[command]):raise AccountError('矢量路径坐标不完整。')
    return value

def load_vectors(public_root):
    root=Path(public_root)
    choices=[root/'data/map-vectors.json',root.parent/'data/map-vectors.json']
    source=next((p for p in choices if p.is_file()),None)
    if source is None:return None
    key=(str(source.resolve()),source.stat().st_mtime_ns,source.stat().st_size)
    if key not in _CACHE:
        value=json.loads(source.read_text(encoding='utf-8'))
        if value.get('schemaVersion')!=1 or not isinstance(value.get('objects'),list):raise AccountError('矢量地图数据无效。',503)
        ids=[o.get('id') for o in value['objects']]
        if len(ids)!=len(set(ids)):raise AccountError('矢量对象编号重复。',503)
        _CACHE.clear();_CACHE[key]=value
    return _CACHE[key]

def vector_patch(original,patch):
    allowed={'x','y','width','height','color','fill','lineWidth','text','fontSize','hidden','opacity','path','vertical'}
    if not isinstance(patch,dict) or not patch or set(patch)-allowed:raise AccountError('矢量对象字段无效。')
    result=copy.deepcopy(patch)
    for key,value in result.items():
        if key in ('hidden','vertical'):
            if type(value) is not bool:raise AccountError('矢量显示选项无效。')
        elif key in ('x','y','width','height','lineWidth','fontSize','opacity'):
            limits={'x':(-65536,65536),'y':(-65536,65536),'width':(.1,65536),'height':(.1,65536),'lineWidth':(0,512),'fontSize':(1,1000),'opacity':(0,1)}
            lo,hi=limits[key]
            if type(value) not in (int,float) or not math.isfinite(value) or not lo<=value<=hi:raise AccountError('矢量坐标或尺寸无效。')
        elif key in ('color','fill'):
            from world import color
            result[key]=color(value,True)
        elif key=='text':
            if original['kind']!='text' or not isinstance(value,str) or not value.strip() or '\0' in value or len(value)>2000:raise AccountError('矢量文字无效。')
        elif key=='path':
            if original['kind']!='path':raise AccountError('该对象没有路径。')
            valid_path(value)
    return result
