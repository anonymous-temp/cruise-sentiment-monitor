# 世纪游轮舆情监测引擎（sentinel）运行手册

定时任务由 `deploy/jobs.sh` 调度（见 `deploy/README.md`）；这里说明各模块和手动操作。

## 模块

| 文件 | 作用 |
|---|---|
| config/entities.yaml | 品牌（世纪 + 名单竞品 + 名单外跟踪）、船名、未点名关联词、航线、风险检索词 |
| config/taxonomy.yaml | 五大类负面子类关键词、问题类型、关注主题、品牌动态与营销识别、发布主体类型 |
| config/risk_rules.yaml | 三级风险规则与分平台阈值、聚集与增速规则、响应时效、个案专项盯防 |
| config/facts.yaml | 品牌事实库（不实或易误解内容识别） |
| config/campaigns.yaml | 传播节点 |
| config/wecom.local.example.json | 企业微信群机器人配置模板（复制为 wecom.local.json） |
| engine.py | 条目统一 → 品牌/船/航线识别（含未点名关联、评论区语境、海轮排除）→ 情感 → 分类 → 单条风险 → 事件归并 → 事件风险 |
| watch.py | 个案专项盯防，每次 engine run 时执行 |
| workflow.py | 预警生成与推送、传播跟踪、工单建档/分配/更新/核实/归档/台账、未送达重试与升级 |
| analytics.py、build_dashboard.py | 看板数据与离线看板（web/dashboard_template.html） |
| briefs.py、brief_writer.py、poster.py | 晨报、每日动态与周报入口；dsh 写作、校对、按校验意见修改，程序逐项校验；发帖方识别 |
| weekly/ | 周报生成（Word + 企业微信摘要） |
| push.py | 企业微信推送（群机器人自动拆分、文件附件；未配置时写 outbox/） |

## 数据

- data/sentinel.db：items（全部条目及分类）、events、alerts、tracking、cases、case_log、watch_hits
- data/collect.db：采集库（TikHub 社媒、OTA 点评、热榜、指数、搜索联想词、话题量、采集台账）
- data/weekly/：每周周报的结构化存档（舆情助手据此回答追问）
- outbox/：未配置企业微信时的待发消息

## 工单操作

    python3 sentinel/workflow.py cases --status 待分配 [--dept 客服] [--type 服务] [--ship 世纪荣耀号] [--voyage 2026-11]
    python3 sentinel/workflow.py assign C... --dept 客服 --owner 姓名
    python3 sentinel/workflow.py update C... --progress 处理中|已回应|跟踪中 --verify 属实|夸大|不实|待核实 --measures "..." --note "..."
    python3 sentinel/workflow.py archive C... --result "..."
    python3 sentinel/workflow.py export

## 预警规则要点

- 一级：发现即推送并 @ 指定人；二级：推送并持续跟踪；已推送事件只在等级上调、新增内容或互动增长 ≥50% 时再提醒。
- 中性或好评里写到受伤、食品安全、群体投诉、维权的内容逐句识别，进入人工复核（needs_review），至少二级。
- 预警送达成功才算已预警；失败按退避重试，超过次数或一级超 15 分钟未送达走升级通道。
- 评分只用真实星级（rating_star）；同程标志位、途牛满意度只用于情感判断。
