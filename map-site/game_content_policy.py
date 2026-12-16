"""Shared, deterministic story-input and output restrictions; no model calls."""
import json
from pathlib import Path
import re
import unicodedata

ROOT=Path(__file__).resolve().parent
SOURCE=next(path for path in (ROOT/'agent-runtime/content-policy.json',ROOT.parent/'agent-runtime/content-policy.json') if path.is_file())
POLICY=json.loads(SOURCE.read_text(encoding='utf-8'))
NARRATION=json.loads((SOURCE.parent/'world-contract.json').read_text(encoding='utf-8')).get('narration',{})
NARRATION_PATTERNS=tuple(re.compile(value) for value in NARRATION.get('patterns',[]))
MESSAGE=POLICY['message']
OPAQUE=set(POLICY['opaqueKeys'])

def compact(value):
    return ''.join(c for c in unicodedata.normalize('NFKC',value).lower() if unicodedata.category(c)[0] in 'LN')

TERMS=tuple(compact(value) for value in POLICY['terms'])
ALIASES=tuple(re.compile(r'(?:^|[^a-z0-9])'+re.escape(value.lower())+r'(?:$|[^a-z0-9])') for value in POLICY['latinAliases'])
PATTERNS=tuple(re.compile(value) for value in POLICY['patterns'])

class ContentPolicyError(ValueError):
    pass

def restricted_text(value):
    if not isinstance(value,str) or not value or value.startswith('data:image/'):return False
    normalized=compact(value)
    return (any(term in normalized for term in TERMS) or any(pattern.search(unicodedata.normalize('NFKC',value).lower()) for pattern in ALIASES)
            or any(pattern.search(normalized) for pattern in PATTERNS))

def restricted_payload(value,key=''):
    if key in OPAQUE:return False
    if isinstance(value,str):return restricted_text(value)
    if isinstance(value,list):return any(restricted_payload(item) for item in value)
    if isinstance(value,dict):return any(restricted_payload(item,name) for name,item in value.items())
    return False

def validate_payload(value):
    if restricted_payload(value):raise ContentPolicyError(MESSAGE)

def redact_payload(value,key=''):
    if key in OPAQUE:return value
    if isinstance(value,str):return '【内容已屏蔽】' if restricted_text(value) else value
    if isinstance(value,list):return [redact_payload(item) for item in value]
    if isinstance(value,dict):return {name:redact_payload(item,name) for name,item in value.items()}
    return value

def narration_issue(value,source=None):
    """Reject narrator padding, while preserving an attributed in-world denial."""
    original=json.dumps(source or {},ensure_ascii=False)
    def speech(match):
        words=next(item for item in match.groups() if item is not None)
        prefix=value[max(0,match.start()-70):match.start()]
        return '' if words in original and re.search(r'(?:称|表示|否认|声称|宣称|声明|解释|辩称|反驳|答复|回应)[：:，,\s]*$',prefix) else match.group()
    plain=re.sub(r'“([^”]{1,2000})”|「([^」]{1,2000})」|"([^"\n]{1,2000})"',speech,value)
    plain=''.join('' if part.strip() in original and re.search(r'(?:称|表示|否认|声称|宣称|声明|解释|辩称|反驳|答复|回应)',part) else part
                  for part in re.findall(r'[^，,。！？；;\n]+[，,。！？；;\n]?|[，,。！？；;\n]',plain))
    return any(pattern.search(plain) for pattern in NARRATION_PATTERNS)

def result_report(summary,actor_name='',outcome=None,feedback=None):
    """Free, bounded fallback for a committed result; never paste an audit."""
    sentences=[part.strip() for part in re.findall(r'[^。！？；\n]+[。！？；\n]?|[。！？；\n]',summary) if part.strip()]
    sentences=[part for part in sentences if not narration_issue(part,{'summary':summary})]
    selected=sentences if sum(map(len,sentences))<=320 else sentences[:1]+sentences[-1:]
    text=''.join(selected)
    for name in actor_name if isinstance(actor_name,list) else [actor_name]:
        if name and text.startswith(name):
            text='您'+text[len(name):]
            break
    if outcome in ('partial','failure') and feedback:
        reason=feedback.get('reason','').strip()
        if reason and reason not in text and not narration_issue(reason):text+='\n'+reason
        steps=feedback.get('nextSteps',[])
        if steps and not narration_issue(steps[0]):text+='\n'+steps[0]
    return text or '这次办理结果已保存，汇报暂时中断。'
