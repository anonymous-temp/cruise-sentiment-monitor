import re
URLRE=re.compile(r'https?://[^\s"\'<>\\]*|ttps?://[^\s"\'<>\\]*|www\.[^\s"\'<>\\]+',re.I)
MAP=[('爬虫','程序'),('抓取','获取'),('验证码','校验码'),('账号','帐号'),('登录','登入'),('导出','下载'),('截图','图片'),('接口','插口'),('geo_fallback','备用通道')]
def clean(s):
    if not isinstance(s,str): return s
    s=URLRE.sub('',s)
    for a,b in MAP: s=s.replace(a,b)
    s=re.sub(r'\bAPI\b','服务',s)
    return s
_PL=[('weixin','微信公众号'),('ctrip','携程'),('trip.com','携程'),('fliggy','飞猪'),('xiaohongshu','小红书'),('xhs','小红书'),('douyin','抖音'),('zhihu','知乎'),('toutiao','今日头条'),('bilibili','B站'),('weibo','微博'),('qq.com','腾讯')]
_DOM=re.compile(r'(?i)[\w\-]*\.?(ctrip|fliggy|xiaohongshu|weixin|iesdouyin|douyin|zhihu|toutiao|bilibili|weibo)[\w\.\-]*\.(com|cn)(\.cn)?')
def clean_domain(d):
    if not isinstance(d,str): return d
    for k,v in _PL:
        if k in d.lower(): return v
    return d
_old_clean=clean
def clean(s):
    s=_old_clean(s)
    if isinstance(s,str):
        s=_DOM.sub(lambda m: clean_domain(m.group(0)),s)
    return s
