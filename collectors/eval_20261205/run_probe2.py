from scrapling_probe import *
import json
wx=json.load(open('/workspace/cruise_monitor/collectors/ext/data/20261128/public_urls.json'))['wechat']
for i,x in enumerate(wx[:3]): probe(f"wechat_mp_{i}",x['url'],expect="rich_media|世纪|游轮")
probe("xhs_note_2","https://www.xiaohongshu.com/explore/68d7dfd7000000001300510a",expect="三峡")
probe("tongcheng_youlun_company","https://www.ly.com/youlun/cruisecompany-century%20cruises-Voyage.html",expect="世纪")
probe("tongcheng_youlun_ship","https://www.ly.com/youlun/shipTeamDetail-2-606-3861.html",expect="世纪|游轮")
probe("comp_yangziexplorer","https://www.yangziexplorer.com/",expect="Explorer")
probe("comp_yangtzegold","http://www.yangtzegoldcruises.com/",expect="黄金")
probe("comp_cmhk_news","https://www.cmhk.com/",expect="长江")
probe("century_official","https://www.centurycruises.com/",expect="Century|世纪")
probe("century_official_cn","https://www.centurytrip.com/",expect="世纪")
probe("sanxiacruise_reseller","https://www.sanxiacruise.com/",expect="游轮")
probe("gov_hubei_news","http://jtt.hubei.gov.cn/bmdt/tzdt/202611/t20261112_6084250.shtml",expect="游轮")
print("done")
