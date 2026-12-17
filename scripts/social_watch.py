#!/usr/bin/env python3
"""社媒服务恢复后自动补采：每 5 分钟检查就绪状态；就绪后运行 social 采集与 normalize。最长等待到次日 07:00（上海）。"""
import time, datetime as dt, subprocess, sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import monitor_social_llm as M
C = M.cfg()["social"]; s = M.sess(C)
deadline = dt.datetime.now().astimezone().replace(hour=7, minute=0, second=0, microsecond=0) + dt.timedelta(days=1 if dt.datetime.now().hour >= 7 else 0)
M.log(msg="social_watch_start", until=deadline.isoformat())
last_disc = 0
while dt.datetime.now().astimezone() < deadline:
    if time.time() - last_disc > 1800:   # 每30分钟读取一次服务端平台枚举（服务宕机时也可用），新增平台自动并入采集
        try: M.discover_platforms()
        except Exception as e: M.log(msg="discover_error", error=str(e)[:120])
        last_disc = time.time()
    try: r = s.get(s.base + "/health/ready", timeout=20); ok = r.status_code == 200
    except Exception: ok = False
    if ok:
        M.log(msg="social_ready_start_collect")
        try: M.discover_platforms()
        except Exception as e: M.log(msg="discover_error", error=str(e)[:120])
        subprocess.call([sys.executable, os.path.join(os.path.dirname(__file__), "monitor_social_llm.py"), "social", "--inflight", "3"])
        subprocess.call([sys.executable, os.path.join(os.path.dirname(__file__), "monitor_social_llm.py"), "normalize"])
        subprocess.call([sys.executable, os.path.join(os.path.dirname(__file__), "..", "sentinel", "collect_social_ext.py"), "--group", "all", "--wait-ready", "600"])
        M.log(msg="social_collect_finished"); break
    time.sleep(300)
else: M.log(msg="social_watch_gave_up")
