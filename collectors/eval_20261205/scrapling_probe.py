#!/usr/bin/env python3
"""Scrapling 普通 Fetcher 探测（仅公开页；同站间隔>=6s；每站<=20次；遇墙即停该站，不重试）。
输出 scrapling_out/probe_results.json + 各页 html 摘录。"""
import json, os, re, sys, time
from urllib.parse import urlparse
from scrapling.fetchers import Fetcher
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "scrapling_out"); os.makedirs(OUT, exist_ok=True)
WALL = re.compile(r"登录|扫码登录|验证码|滑块|安全验证|访客|Visitor|captcha|人机|访问受限|拒绝访问|Access Denied|系统忙|异常访问|请稍后再试|verify|aliyun_waf|antispider|403 Forbidden|Just a moment", re.I)
HOST_N, LAST, STOPPED = {}, {}, set()
RES = []
def probe(tag, url, host_key=None, min_gap=6, expect=None, **kw):
    h = host_key or urlparse(url).netloc
    if h in STOPPED: RES.append(dict(tag=tag, url=url, verdict="skipped(host stopped)")); return None
    if HOST_N.get(h, 0) >= 20: RES.append(dict(tag=tag, url=url, verdict="skipped(quota)")); return None
    gap = time.time() - LAST.get(h, 0)
    if gap < min_gap: time.sleep(min_gap - gap)
    HOST_N[h] = HOST_N.get(h, 0) + 1; LAST[h] = time.time()
    r = dict(tag=tag, url=url)
    try:
        p = Fetcher.get(url, timeout=25, stealthy_headers=False, follow_redirects=True, **kw)
        body = p.body if isinstance(p.body, (bytes, bytearray)) else str(p.body).encode()
        txt = body.decode("utf-8", "ignore")
        plain = re.sub(r"<script.*?</script>|<style.*?</style>|<[^>]+>", " ", txt, flags=re.S)
        plain = re.sub(r"\s+", " ", plain).strip()
        wall = WALL.findall(plain[:3000]) if len(plain) < 4000 else WALL.findall(plain[:600])
        r.update(status=p.status, final_url=str(p.url), bytes=len(body), text_len=len(plain), wall=list(set(wall))[:5], title=(re.search(r"<title[^>]*>(.*?)</title>", txt, re.S) or [None, ""])[1].strip()[:80], sample=plain[:200])
        hit = expect and re.search(expect, txt)
        r["expect_hit"] = bool(hit) if expect else None
        if p.status in (401, 403, 412, 418, 429, 456, 503) or (wall and len(plain) < 1500): r["verdict"] = "BLOCKED"; STOPPED.add(h)
        elif len(plain) < 200: r["verdict"] = "EMPTY_SHELL"; STOPPED.add(h)
        else: r["verdict"] = "OK" if (not expect or hit) else "OK_NO_MATCH"
        open(os.path.join(OUT, f"{tag}.html"), "wb").write(body[:400000])
    except Exception as e:
        r.update(verdict="ERROR", err=str(e)[:200])
    RES.append(r); print(r["tag"], r.get("status"), r["verdict"], r.get("text_len"), r.get("wall"), flush=True)
    json.dump(RES, open(os.path.join(OUT, "probe_results.json"), "w"), ensure_ascii=False, indent=1)
    return r
