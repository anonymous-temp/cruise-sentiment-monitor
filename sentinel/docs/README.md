# 世纪游轮舆情监测系统（sentinel）— 运行手册

目录：仓库内 `sentinel/`

## 一键运行
    python3 sentinel/run.py --asof YYYY-MM-DD            # 分类→预警/工单→看板→报告
    python3 sentinel/run.py --asof YYYY-MM-DD --collect  # 先补采新增竞品与风险关键词（社媒服务可用时）

## 模块
| 文件 | 作用 | 对应需求 |
|---|---|---|
| config/entities.yaml | 11个品牌（世纪+9家名单竞品+总统·名单外）、船名、未点名关联词、航线、风险检索词 | 一.1、二.1 |
| config/taxonomy.yaml | 五大类负面子类关键词、问题类型、责任部门、关注主题、品牌动态/营销识别、发布主体类型 | 一.2、一.3、二.2 |
| config/risk_rules.yaml | 三级风险规则与分平台阈值、聚集/增速规则、响应时效 | 一.3②、一.4 |
| config/facts.yaml | 品牌事实库（不实/易误解识别） | 一.2③ |
| config/campaigns.yaml | 传播节点（梦想号官宣/首航、双11、春节预售） | 四.2 |
| config/wecom.local.example.json | 企业微信群机器人配置模板（复制为 wecom.local.json 填地址） | 一.4 |
| collect_social_ext.py | 新增竞品/风险词补采（复用现有社媒采集服务，断点续跑） | 一.1、二.1 |
| engine.py | 统一条目→品牌/船/航线识别（含未点名关联、评论区帖子语境）→情感→分类→信息状态→单条风险→事件归并→事件风险 | 一.1–一.3 |
| workflow.py | 预警生成与企业微信推送、动态跟踪快照、工单建档/分配/更新/核实/归档/查询/台账 | 一.4、一.5 |
| analytics.py | 看板数据、周报指标、竞品声量/口碑、GEO选题、品牌力月/季/年、节点评估 | 二.2、三、四 |
| build_dashboard.py + web/dashboard_template.html | 离线监控看板（单文件HTML，可筛选、可下载CSV） | 三.1、三.3 |
| reports.py | 基线标准、周报、品牌力报告（docx，内部资料，自动查禁用词）与明细xlsx | 三.2、四.3 |

## 数据
- data/sentinel.db：items（全部条目及分类）、events（事件）、alerts、tracking、cases、case_log
- data/items_classified.csv、events.csv、dashboard.json、brandpower_*.csv、campaign_eval.csv
- data/ext_items.csv：其他渠道（资讯/新闻/论坛、后续公众号等）规范化条目，字段同 items
- outbox/：未配置企业微信时的预警消息（markdown）

## 工单操作
    python3 sentinel/workflow.py cases --status 待分配 [--dept 客服] [--type 服务] [--ship 世纪荣耀号] [--voyage 2026-11]
    python3 sentinel/workflow.py assign C... --dept 客服 --owner 姓名
    python3 sentinel/workflow.py update C... --progress 处理中|已回应|跟踪中 --verify 属实|夸大|不实|待核实 --measures "..." --note "..."
    python3 sentinel/workflow.py archive C... --result "..."
    python3 sentinel/workflow.py export

## 企业微信
复制 config/wecom.local.example.json 为 config/wecom.local.json，填 webhook_url，运行 `workflow.py test-wecom` 验证。
一级：发现即推送并@指定人；二级：推送并持续跟踪；已推送事件仅在等级上调/新增内容/互动增长≥50%时再提醒。

## 2026-12-15 修订要点
- 风险陈述与整体情感分开判断：中性或好评里写到受伤、食品安全、群体投诉、维权的内容逐句识别（排除演练、假设、否定、设备介绍），进入人工复核（items.needs_review / risk_signal），至少二级。
- 个案专项盯防（risk_rules.yaml case_watch）由 watch.py 在每次 engine run 时独立执行，结果在 watch_hits / watch_log，workflow sync 推送并以“专项盯防”建档，负责人取规则 owner。
- 事件升级按真实滚动窗口统计独立负面（转载、重复、美团/点评双端展示的同一条不重复计数）；多平台规则按自然日表述。
- 预警只有送达成功才算已预警；失败按退避重试（workflow.py retry），超过次数或一级超 15 分钟未送达走升级通道。事件暂时从数据中消失时工单不自动归档，只标“待核对”；同一批原文换了事件编号会接回原工单。
- 评分口径：只有真实星级（rating_star）进入平均评分；同程标志位、途牛三档满意度只用于情感判断。飞猪按商品 ID 映射品牌，认不出的留空待核验。
- 看板新增：数据完整性（采集台账）、待复核风险陈述、专项盯防命中；本期未采到的渠道顶部提示。

## 约束
- 登录采集只用企业采集专用账号（collectors/ota）；遇验证即停，不绕过；令牌只在本机配置文件。
- 对外文档不出现平台链接与技术实现用语（reports.py 自动校验）。
