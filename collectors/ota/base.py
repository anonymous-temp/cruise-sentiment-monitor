"""平台采集器基类。平台模块只需实现 discover() 和 fetch_reviews()，可选 snapshots()。

流程：加锁打开持久化浏览器 → 登录态检查/自动恢复 → 发现对象（并套用 targets.yaml 映射）→
      按对象增量采集（本品牌优先，竞品按日期轮换顺序，预算耗尽时台账记下未覆盖对象）→ 每对象一个事务入库 →
      写台账 → 重导出 ext CSV。
"""
from __future__ import annotations

import datetime as dt
import traceback
from typing import Iterable, Iterator, Optional

from auth import LoginManager
from browser import Pacer, open_context, platform_cfg
from common import (AuthExpired, Blocked, BudgetExhausted, CollectError, LayoutChanged, ProductSnapshot, Review, Target,
                    apply_mapping, load_yaml, now, today)
from notify import Notifier
from store import Store

SELF_BRAND = "世纪"


class BaseCrawler:
    key = ""            # platforms.yaml 中的键：tongcheng / qunar / fliggy / meituan / dianping
    name = ""           # 展示名：同程 / 去哪儿 / 飞猪 / 美团 / 大众点评
    needs_login = True
    max_consecutive_errors = 3

    def __init__(self, store: Optional[Store] = None, notifier: Optional[Notifier] = None, headless: bool = True,
                 since_days: int = 7, budget: Optional[int] = None, only: Optional[set] = None, max_pages: Optional[int] = None):
        self.store = store or Store()
        self.notifier = notifier or Notifier()
        self.headless = headless
        self.since = (now().date() - dt.timedelta(days=since_days)).isoformat()
        self.since_days = since_days
        self.pacer = Pacer(self.key, budget)
        self.only = only or set()
        self.cfg = platform_cfg(self.key)
        self.targets_cfg = load_yaml("targets.yaml").get(self.key) or {}
        self.max_pages = max_pages or int(self.cfg.get("max_pages_per_object", 20))
        self.log: list[str] = []

    # ------------------------------------------------------------ 子类实现
    def discover(self, ctx, page) -> list[Target]:
        raise NotImplementedError

    def fetch_reviews(self, ctx, page, t: Target, since: str) -> Iterator[Review]:
        """按时间倒序产出评价；早于 since 的可以停止翻页（重叠窗口由 since 保证）。"""
        raise NotImplementedError

    def snapshots(self, ctx, page, targets: list[Target]) -> list[ProductSnapshot]:
        return []

    # ------------------------------------------------------------ 公共工具
    def mapped(self, object_type: str, object_id: str, title: str = "", ship_text: str = "", company: str = "", **kw) -> Target:
        m = apply_mapping(self.key, str(object_id), title, ship_text, company)
        return Target(platform=self.name, object_type=object_type, object_id=str(object_id), title=title, brand=m["brand"], ship=m["ship"],
                      mapping_status=m["mapping_status"], self_operated=m["self_operated"], **kw)

    def wanted(self, t: Target) -> bool:
        """只采监测品牌的对象；未识别品牌的对象保留在 targets 表里待人工核验映射，不采评价。"""
        if self.only:
            return t.object_id in self.only or t.key in self.only
        brands = self.targets_cfg.get("include_brands")
        if not t.brand:
            return bool(self.targets_cfg.get("include_unmapped", False))
        return not brands or t.brand in brands

    def order(self, targets: list[Target]) -> list[Target]:
        """本品牌优先；竞品按日期轮换起点，避免预算不够时每次都漏同一批。"""
        own = [t for t in targets if t.brand == SELF_BRAND]
        rest = sorted([t for t in targets if t.brand != SELF_BRAND], key=lambda t: t.key)
        if rest:
            k = now().timetuple().tm_yday % len(rest)
            rest = rest[k:] + rest[:k]
        return own + rest

    def review(self, t: Target, **kw) -> Review:
        """用对象上的品牌/船/映射状态填充一条评价。"""
        base = dict(platform=self.name, object_type=t.object_type, object_id=t.object_id, object_title=t.title, brand=t.brand, ship=t.ship,
                    mapping_status=t.mapping_status, self_operated=t.self_operated, shop_id=t.shop_id, shop_name=t.shop_name, url=t.url,
                    source_channel=self.key)
        base.update(kw)
        m = self._dated_mapping(t.object_id, str(kw.get("publish_time") or "")[:10])
        if m:   # 对象在不同时期归属不同品牌（如更名/转手的船）：按评价发布日期取映射
            base.update(brand=m.get("brand", ""), ship=m.get("ship", base["ship"]), mapping_status="已核验",
                        self_operated=m.get("self_operated", base["self_operated"]))
        return Review(**base)

    def _dated_mapping(self, object_id: str, day: str) -> dict:
        """targets.yaml mapping 中写了 valid_from/valid_to 的条目表示“归属期”，按评价发布日期匹配；没写有效期的条目只在对象层生效。"""
        if not day:
            return {}
        for m in self.targets_cfg.get("mapping") or []:
            if str(m.get("object_id")) != str(object_id) or not (m.get("valid_from") or m.get("valid_to")):
                continue
            if str(m.get("valid_from") or "0000") <= day <= str(m.get("valid_to") or "9999"):
                return m
        return {}

    def note(self, msg: str) -> None:
        self.log.append(f"{now():%H:%M:%S} {msg}")
        print(f"[{self.key}] {msg}", flush=True)

    # ------------------------------------------------------------ 主流程
    def run(self) -> dict:
        run_id = self.store.start_run(self.name, self.since, today())
        status, error, expected, detail = "ok", "", 0, {}
        try:
            with open_context(self.key, headless=self.headless) as ctx:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                if self.needs_login:
                    detail["login"] = LoginManager(self.key, ctx, self.notifier, hooks=self).ensure(page)
                targets = [t for t in self.discover(ctx, page) if t]
                self.store.upsert_targets(targets)
                todo = self.order([t for t in targets if self.wanted(t)])
                expected = len(todo)
                detail["discovered"] = len(targets)
                detail["unmapped"] = sum(1 for t in targets if not t.brand)
                errs = 0
                for i, t in enumerate(todo):
                    try:
                        revs = []
                        self.object_incomplete = ""      # 平台模块在翻页提前中断（还有下一页却没拿到）时写原因
                        for r in self.fetch_reviews(ctx, page, t, self.since):
                            if r.content:
                                revs.append(r)
                        res = self.store.save_object(run_id, self.name, t, revs, complete=not self.object_incomplete)
                        if self.object_incomplete:
                            self.note(f"{t.key} 未读完：{self.object_incomplete}（游标不前移，下次重读）")
                        self.note(f"{t.brand}/{t.title[:24]} 评价{res['rows']} 新增{res['new']} 变更{res['updated']}")
                        errs = 0
                    except BudgetExhausted as e:
                        status = "partial"
                        error = f"{e}；未覆盖 {len(todo) - i} 个对象"
                        for left in todo[i:]:
                            self.store.object_failed(run_id, self.name, left, "skipped_budget", str(e))
                        break
                    except (Blocked, AuthExpired):
                        for left in todo[i:]:
                            self.store.object_failed(run_id, self.name, left, "skipped_stop", "平台停止")
                        raise
                    except Exception as e:      # 单个对象失败不影响其他对象；连续失败多次视为页面结构变化
                        errs += 1
                        self.store.object_failed(run_id, self.name, t, "error", f"{type(e).__name__}: {e}")
                        self.note(f"对象失败 {t.key}: {type(e).__name__}: {e}")
                        if errs >= self.max_consecutive_errors:
                            for left in todo[i + 1:]:
                                self.store.object_failed(run_id, self.name, left, "skipped_stop", "连续失败停止")
                            raise LayoutChanged(f"连续 {errs} 个对象失败，最后一次：{type(e).__name__}: {e}")
                try:
                    snaps = self.snapshots(ctx, page, targets)
                    if snaps:
                        detail["snapshots"] = self.store.save_snapshots(snaps)
                    if getattr(self, "snapshot_partial", False) and status == "ok":   # 经营快照没采全（预算/出错）也要在台账体现
                        status, error = "partial", (error + "；" if error else "") + "经营快照部分覆盖"
                except (Blocked, AuthExpired):
                    raise
                except CollectError as e:
                    detail["snapshot_error"] = str(e)
        except CollectError as e:
            status, error = e.status, str(e)
            self._alert(status, error)
        except Exception as e:
            status, error = "error", f"{type(e).__name__}: {e}"
            detail["trace"] = traceback.format_exc()[-1500:]
            self._alert(status, error)
        detail["log"] = self.log[-60:]
        detail["actions"] = self.pacer.used
        res = self.store.finish_run(run_id, status, expected, error, detail)
        path, n = self.store.export_ext(self.name)
        res.update(platform=self.name, export=path, exported=n)
        return res

    def _alert(self, status: str, error: str) -> None:
        if status in ("need_verify", "parser_broken", "error"):
            label = {"need_verify": "遇到平台验证，已停止（不做绕过）", "parser_broken": "页面结构变化，解析器需要更新", "error": "采集异常"}[status]
            self.notifier.text(f"【采集异常】{self.name}：{label}。{error[:300]}。本平台本次数据在报告中标为“未采到/部分覆盖”。")


def iter_pages(max_pages: int) -> Iterable[int]:
    return range(1, max_pages + 1)
