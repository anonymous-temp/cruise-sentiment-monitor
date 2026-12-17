#!/usr/bin/env python3
"""公开页面探测：真实 Chrome（独立临时配置，无登录）打开页面，记录 JSON 响应与页面文本，遇验证页即停。"""
import sys, json, re, time, asyncio
from playwright.async_api import async_playwright
CHAL = re.compile(r"验证码|滑块|安全验证|人机验证|访问异常|请完成验证|verify\.meituan|yoda|captcha|punish|拖动", re.I)
async def main(url, out, wait=8, scroll=2, mobile=True):
    async with async_playwright() as p:
        b = await p.chromium.launch(executable_path="/usr/bin/google-chrome", headless=True, args=["--no-first-run"])
        ctx = await b.new_context(**(p.devices["iPhone 13"] if mobile else {}), locale="zh-CN")
        pg = await ctx.new_page(); js = []
        async def onresp(r):
            ct = r.headers.get("content-type", "")
            if "json" in ct or "javascript" in ct and "callback" in r.url:
                try: body = await r.text()
                except Exception: body = ""
                js.append({"url": r.url, "status": r.status, "len": len(body), "body": body[:200000]})
        pg.on("response", onresp)
        try: await pg.goto(url, wait_until="domcontentloaded", timeout=45000)
        except Exception as e: print("goto err", e)
        await pg.wait_for_timeout(wait * 1000)
        for _ in range(scroll):
            await pg.mouse.wheel(0, 2500); await pg.wait_for_timeout(2500)
        txt = await pg.inner_text("body") if await pg.query_selector("body") else ""
        html = await pg.content()
        chal = bool(CHAL.search(pg.url + txt[:3000]))
        json.dump({"url": url, "final": pg.url, "title": await pg.title(), "challenge": chal, "text": txt[:50000], "json": js}, open(out, "w"), ensure_ascii=False)
        open(out + ".html", "w").write(html)
        print("final", pg.url, "| title", await pg.title(), "| challenge", chal, "| json", len(js), "| text", len(txt))
        for j in js: print("  ", j["status"], j["len"], j["url"][:180])
        await b.close()
if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2], mobile=(len(sys.argv) < 4 or sys.argv[3] != "pc")))
