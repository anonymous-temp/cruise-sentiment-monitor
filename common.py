import json
AT='/home/box/.cursor/projects/workspace/agent-tools/'
def load(name):
    raw=open(AT+name,encoding='utf-8').read()
    i=raw.find('{'); i2=raw.find('[')
    cands=[x for x in (i,i2) if x>=0]
    j=raw[min(cands):]
    d=json.loads(j)
    if isinstance(d,dict) and 'result' in d: d=d['result']
    return d
