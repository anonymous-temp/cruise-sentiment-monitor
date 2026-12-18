# 冠达世纪游轮 舆情与竞品监测服务

服务部署在服务器上长期运行：定时采集社媒与 OTA 点评，识别品牌、船名、情感和风险，发预警，每天出晨报和每日动态，每周一出周报。
分析与写作由服务器上的 dsh（DeepSeek Harness 0.3）完成；程序只负责计算数字、校验 dsh 写出的内容、排版和推送。

本仓库只放代码、规则配置和配置模板，不含采集数据、报告产出、日志和任何密钥。

## 目录结构

| 路径 | 说明 |
|---|---|
| `collectors/tikhub/` | TikHub 社媒采集：抖音、小红书（含蒲公英兜底）、快手、微博、B站、知乎、视频号、公众号的关键词搜索与评论，竞品与船名，官方账号，热榜，事件传播追踪，搜索联想词、小红书搜索指数、微博话题（见 `collectors/tikhub/README.md`） |
| `collectors/ota/` | 携程公开点评（`ctrip_api.py`）与同程、去哪儿、飞猪、美团、大众点评登录态采集（见 `collectors/ota/README.md`） |
| `collectors/index/` | 百度指数、抖音指数日度数据（见 `collectors/index/README.md`） |
| `collectors/ext/` | 各渠道数据合并入引擎（`merge_ext.py`） |
| `sentinel/` | 监测引擎：品牌/船名识别、情感与负面分类、风险分级、事件归并、预警与工单（`engine.py`、`workflow.py`、`watch.py`），看板数据（`analytics.py`、`build_dashboard.py`），企业微信推送（`push.py`） |
| `sentinel/briefs.py`、`brief_writer.py`、`poster.py` | 晨报与每日动态：程序整理事实和原帖，dsh 写初稿、校对、按校验意见修改，程序逐项校验；`poster.py` 区分品牌官方、分销商、达人、网友 |
| `sentinel/weekly/` | 周报（Word + 企业微信摘要）：数据汇总、口碑评分与归因、问题编号、舆情内容分析、图表与排版 |
| `sentinel/config/` | 实体库、负面分类体系、风险规则、品牌事实库、传播节点、业务口径（YAML） |
| `assistant/` | dsh 配置与入口：企业微信里的舆情助手（只读数据工具），以及报告用的分析引擎 `bin/analyze.sh`（见 `assistant/README.md`） |
| `deploy/` | 服务器部署、同步与定时任务（见 `deploy/README.md`） |
| `scripts/` | 引擎仍在用的旧社媒数据读取（`monitor_social_llm.py`）与负面分类词表（`neg_taxonomy.py`） |
| `monitor/themes.yaml` | 监测主题与查询词 |

## 运行

部署、定时任务和推送去向见 `deploy/README.md`。手动运行：

```bash
python3 sentinel/briefs.py morning --ai            # 晨报（不加 --send 只生成不推送）；daily = 每日动态
python3 sentinel/briefs.py weekly --ai             # 上一周周报 Word 与企业微信摘要；--send 推送
python3 sentinel/engine.py run --asof YYYY-MM-DD   # 分类、风险判定、事件归并
python3 sentinel/workflow.py cases --status 待分配  # 工单查询
```

测试：`python3 -m pytest sentinel/tests collectors/tikhub/tests`，助手见 `assistant/README.md`。测试数据全部是合成的。

## 配置（密钥不入库）

- TikHub 等服务令牌：`monitor/api_config.local.example.json` 复制为 `monitor/api_docs/api_config.local.json`（600 权限），或用环境变量 `TIKHUB_API_TOKEN`。
- 企业微信：`sentinel/config/wecom.local.example.json` 复制为 `sentinel/config/wecom.local.json`，填三个群机器人（业务群、预警群、运维群）。未配置时消息只写到 `sentinel/outbox/`。
- DeepSeek 密钥：服务器 `/srv/cruise-monitor/assistant.env`（600）。

## 采集约束

- 遇到滑块、验证码、风控页或拦截时立即停止该平台本次采集，不识别、不绕过、不在同一次任务里重试；台账记录并通知运维群。
- 登录采集只用企业采集专用账号，不使用员工个人账号；扫码后自动核对账号，不一致即退出。
- 不注入反检测脚本、不伪造浏览器指纹、不用代理池；低频采集，每次动作间隔与单次动作数有上限。
- 某渠道本期没有采到时，报告不下“无新增”“零负面”的结论；采集缺口只发运维群，不写进业务报告。
