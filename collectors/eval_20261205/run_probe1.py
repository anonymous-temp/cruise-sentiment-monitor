from scrapling_probe import *
Q="%E4%B8%96%E7%BA%AA%E6%B8%B8%E8%BD%AE"
# 新闻/官方 RSS
probe("news_google_rss","https://news.google.com/rss/search?q=%E4%B8%96%E7%BA%AA%E6%B8%B8%E8%BD%AE+when:30d&hl=zh-CN&gl=CN&ceid=CN:zh-Hans",expect="<item>")
probe("news_bing_rss","https://www.bing.com/news/search?q=%E4%B8%96%E7%BA%AA%E6%B8%B8%E8%BD%AE&format=rss",expect="<item>")
probe("news_baidu","https://www.baidu.com/s?rtt=1&bsst=1&cl=2&tn=news&word="+Q,expect="世纪")
probe("news_sogou_web","https://www.sogou.com/web?query="+Q,expect="世纪")
probe("news_cntour","http://www.cntour.cn/h-nd-5279.html",expect="世纪梦想")
probe("news_traveldaily","https://www.traveldaily.cn/article/190748/",expect="世纪")
probe("news_chinadaily","https://cq.chinadaily.com.cn/a/202609/23/WS6ab3bc6ae4b09a165c78c536.html",expect="世纪")
# 携程船页（已有数据源，作对照）
probe("ctrip_ship_page","https://cruise.ctrip.com/newpackage/poi/century_cruises-century_vision?shipId=7631",expect="世纪梦想")
# 同程
probe("tongcheng_ship_www","https://www.ly.com/cruise/",expect="游轮|邮轮")
probe("tongcheng_m_detail","https://m.ly.com/cruise/webapp/detail?lineId=629015",expect="世纪")
# 途牛
probe("tuniu_m_detail","https://m.tuniu.com/cruise/320926436",expect="世纪")
probe("tuniu_www_search","https://www.tuniu.com/guide/search?keyword="+Q)
# 去哪儿
probe("qunar_touch_list","https://touch.dujia.qunar.com/list?query="+Q+"&dep=%E4%B8%8A%E6%B5%B7",expect="世纪")
probe("qunar_www","https://dujia.qunar.com/",expect="去哪儿")
# 马蜂窝
probe("mfw_m_wenda_search","https://m.mafengwo.cn/wenda/search?q="+Q,expect="世纪")
probe("mfw_www_search","https://www.mafengwo.cn/search/q.php?q="+Q,expect="世纪")
probe("mfw_www_cruise","https://www.mafengwo.cn/sales/",expect="马蜂窝")
# 黑猫
probe("heimao_search","https://tousu.sina.com.cn/index/search/?keywords="+Q+"&t=0",expect="世纪")
probe("heimao_home","https://tousu.sina.com.cn/",expect="黑猫")
# 微博
probe("weibo_s","https://s.weibo.com/weibo?q="+Q,expect="世纪")
probe("weibo_m","https://m.weibo.cn/search?containerid=100103type%3D1%26q%3D"+Q,expect="世纪")
# 知乎
probe("zhihu_search","https://www.zhihu.com/search?type=content&q="+Q,expect="世纪")
probe("zhihu_zhuanlan","https://zhuanlan.zhihu.com/p/1938596267",expect="游轮")
# B站
probe("bili_search","https://search.bilibili.com/all?keyword="+Q,expect="世纪")
probe("bili_search_pubdate","https://search.bilibili.com/all?keyword="+Q+"&order=pubdate",expect="世纪")
probe("bili_space","https://space.bilibili.com/489394094",expect="世纪")
# 小红书 / 抖音 / 快手 单页探针
probe("xhs_note_public","https://www.xiaohongshu.com/explore/6a01cdd70000000036019452",expect="光谱号")
probe("xhs_search","https://www.xiaohongshu.com/search_result?keyword="+Q)
probe("douyin_search","https://www.douyin.com/search/"+Q)
probe("kuaishou_search","https://www.kuaishou.com/search/video?searchKey="+Q)
print("done")
