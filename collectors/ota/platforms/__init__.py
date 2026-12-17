"""平台注册表：键 → 模块。每个模块提供 class Crawler(BaseCrawler)。"""
import importlib

REGISTRY = {
    "tongcheng": "platforms.tongcheng",
    "qunar": "platforms.qunar",
    "fliggy": "platforms.fliggy",
    "meituan": "platforms.meituan",
    "dianping": "platforms.dianping",
}


def crawler_class(key: str):
    return importlib.import_module(REGISTRY[key]).Crawler
