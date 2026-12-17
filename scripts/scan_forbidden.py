#!/usr/bin/env python3
import sys,re,subprocess,zipfile
from pathlib import Path
TERMS=['爬虫','抓取','验证码','账号','登录','导出','截图','接口','geo_fallback','browser_pool','yuan851800658','sentinel','localhost','127.0.0.1']
API_RE=re.compile(r'\bapi\b',re.I)
URL=re.compile(r'https?://|www\.|(?:ctrip|fliggy|xiaohongshu|xhslink|weixin|qq\.com|taobao|alitrip)\.',re.I)
def texts(p):
    p=Path(p);s=p.suffix.lower()
    if s=='.docx':
        import docx
        d=docx.Document(p)
        for x in d.paragraphs: yield x.text
        for t in d.tables:
            for r in t.rows:
                for c in r.cells: yield c.text
        for sec in d.sections:
            for x in sec.header.paragraphs+sec.footer.paragraphs: yield x.text
        z=zipfile.ZipFile(p)
        for n in z.namelist():
            if n.endswith('.xml') and ('hyperlink' in n or n.endswith('.rels')): yield z.read(n).decode('utf8','ignore')
    elif s=='.pdf':
        yield subprocess.run(['pdftotext','-layout',str(p),'-'],capture_output=True,text=True).stdout
    elif s=='.xlsx':
        import openpyxl
        wb=openpyxl.load_workbook(p)
        for ws in wb:
            yield ws.title
            for row in ws.iter_rows():
                for c in row:
                    if c.value is not None: yield str(c.value)
                    if c.hyperlink: yield str(c.hyperlink.target)
    elif s in('.html','.htm','.json','.md','.txt'):
        t=p.read_text('utf8','ignore')
        if s in('.html','.htm'):
            from html.parser import HTMLParser
            class P(HTMLParser):
                def __init__(s):super().__init__();s.o=[]
                def handle_data(s,d):s.o.append(d)
                def handle_starttag(s,tag,a):
                    for k,v in a:
                        if k in('href','src') and v: s.o.append(v[:300])
            q=P();q.feed(t);t=' '.join(q.o)
        yield t
for f in sys.argv[1:]:
    hits={}
    for t in texts(f):
        for w in TERMS:
            if w.lower() in t.lower(): hits.setdefault(w,[]).append(t[:60].replace('\n',' '))
        if API_RE.search(t): hits.setdefault('API',[]).append(t[:60])
        for m in URL.finditer(t): hits.setdefault('URL:'+m.group(0),[]).append(t[max(0,m.start()-20):m.start()+40].replace('\n',' '))
    print(Path(f).name, 'HITS' if hits else 'clean')
    for k,v in hits.items(): print('   ',k,len(v),v[:2])
