import json,re,sys
from urllib.parse import urlparse
def load(p):
    t=open(p,encoding='utf-8').read()
    i=t.find('{'); j=t.rfind('}')
    return json.loads(t[i:j+1],strict=False)
def summ(p,kw=('世纪',)):
    d=load(p); rs=d.get('results',[])
    print(p.split('/')[-1],'n=',len(rs))
    for r in rs:
        ex=' '.join(r.get('excerpts') or [])
        hit=any(k in (r['title']+ex) for k in kw)
        print(f"  {r.get('publish_date')} | {urlparse(r['url']).netloc} | hit={hit} | {r['title'][:50]} | exlen={len(ex)}")
if __name__=='__main__':
    kw=tuple(sys.argv[2].split(',')) if len(sys.argv)>2 else ('世纪',)
    summ(sys.argv[1],kw)
