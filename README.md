# 冠达世纪游轮 舆情与竞品监测（代码仓库）

本仓库**只包含监测系统的代码、配置模板与规则配置**，不包含采集数据、报告产出、日志和任何密钥。

## 目录结构

| 路径 | 说明 |
|---|---|
| `scripts/` | 社媒与 AI 助手监测采集（`monitor_social_llm.py`）、社媒服务恢复自动补采（`social_watch.py`）、携程商品/评价周刷新（`refresh_ctrip_*.py`）、销量刷新（`fetch_sales.py`）、AI 助手周采集（`llm_collect_*.py`）、负面分类与标注（`neg_taxonomy.py`、`tag_negative_reviews.py`）、业务口径（`biz_rules.py`）、对外文档清洗与禁用词检查（`sanitize_*.py`、`scan_forbidden.py`）、周报收尾（`weekly_finalize.py`） |
| `collectors/`、`collectors/ext/` | OTA 扩展渠道（途牛、同程、去哪儿等）采集 `ota_ext_collect.py`、马蜂窝、公开资讯/网页、快手等补充渠道 `tikhub_collect.py`、扩展数据合并 `merge_ext.py` |
| `collectors/ota/` | 同程、去哪儿、飞猪、美团、大众点评登录态采集：持久化会话、扫码/短信自动重登、增量与版本化入库、采集台账（见 `collectors/ota/README.md`） |
| `collectors/tikhub/` | TikHub 全平台社媒：抖音、小红书、快手、微博、B站、知乎、视频号、公众号的关键词搜索与评论，10 家竞品与船名，官方账号，热榜，预警事件传播追踪（替代 `collectors/ext/tikhub_collect.py`；见 `collectors/tikhub/README.md`） |
| `assistant/` | 舆情助手（DeepSeek Harness 0.3）：业务人员在企业微信/飞书里提问，助手通过只读数据工具作答（见 `assistant/README.md`） |
| `deploy/` | 服务器部署与定时任务：晨报、每日动态、周报、每天两次风险搜索（07:00/17:00）、每 2 小时热榜与事件追踪、预警重试（见 `deploy/README.md`） |
| `collectors/index/` | 百度指数、抖音指数（巨量算数）日度数据：接口凭证优先，否则用登录会话读取页面数据（见 `collectors/index/README.md`） |
| `collectors/eval_20261205/` | 公开页面采集方案评估脚本（仅普通请求，不使用隐身/绕过功能） |
| `sentinel/` | 舆情监测引擎：品牌/船舶识别、情感与负面分类、风险分级与预警、工单台账、企业微信推送、看板数据、周报/品牌力报告 |
| `sentinel/config/` | 实体库、负面分类体系、风险规则、品牌事实库、传播节点、业务口径（YAML） |
| `sentinel/web/dashboard_template.html` | 离线监控看板模板 |
| `sentinel/docs/` | sentinel 运行手册 |
| `sentinel/weekly/` | 周报生成（Word + 企业微信摘要）：数据汇总、评分、图表、AI 写作与校验 |
| 根目录 `*.py` | 早期携程/飞猪数据入库与解析脚本 |
| `monitor/themes.yaml` | 监测主题、查询词、平台与 AI 助手列表 |
| `monitor/api_config.local.example.json` | 社媒 / AI 助手 / 补充渠道服务配置模板 |
| `sentinel/config/wecom.local.example.json` | 企业微信群机器人配置模板 |

## 安装

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r deploy/requirements.txt
```

## 配置（密钥不入库）

1. 复制 `monitor/api_config.local.example.json` 为 `monitor/api_docs/api_config.local.json`，填入社媒监测服务、AI 助手服务的地址与令牌（以及补充渠道令牌，如有）。
   该文件已被 `.gitignore` 排除，权限建议 `chmod 600`。
2. 也可以不写文件，用环境变量覆盖：
   - `CRUISE_API_CONFIG`：配置文件路径
   - `SOCIAL_API_TOKEN`、`LLM_API_TOKEN`、`TIKHUB_API_TOKEN`：各服务令牌
   - `SOCIAL_API_BASE_URL`、`LLM_API_BASE_URL`：服务地址
3. 企业微信预警：复制 `sentinel/config/wecom.local.example.json` 为 `sentinel/config/wecom.local.json`，填入群机器人地址；未配置时预警写入 `sentinel/outbox/`。

## 运行

### 社媒与 AI 助手监测
```bash
python3 scripts/monitor_social_llm.py health          # 检查服务状态
python3 scripts/monitor_social_llm.py social          # 社媒采集
python3 scripts/monitor_social_llm.py llm             # AI 助手回答采集
python3 scripts/monitor_social_llm.py normalize       # 原始结果整理为 CSV + summary.json
python3 scripts/social_watch.py                       # 服务不可用时等待恢复并自动补采
```

### OTA 周刷新
```bash
python3 scripts/refresh_ctrip_listings.py
python3 scripts/refresh_ctrip_reviews.py
python3 scripts/fetch_sales.py
python3 collectors/ext/ota_ext_collect.py --max-review-calls 1500 --max-pages 2
python3 collectors/ext/merge_ext.py
```

### OTA 登录采集与指数
```bash
python3 collectors/ota/run_ota.py login --platform meituan   # 首次登录：二维码推送到采集运维群，用采集专用账号扫码
python3 collectors/ota/run_ota.py daily --pipeline           # 每日 08:00：采集 → 合并 → 引擎 → 预警/工单
python3 collectors/ota/run_ota.py health                     # 登录态与最近一次采集状态
python3 collectors/index/run_index.py crawl --provider all --days 14
```

### 简报与推送
```bash
python3 sentinel/briefs.py morning --send      # 晨报；daily=每日动态，weekly=周报（附 Word）；--ai 追加 DeepSeek 解读
python3 sentinel/push.py test --group business # 推送测试（配置见 sentinel/config/wecom.local.example.json）
```

### 舆情引擎 / 预警 / 工单 / 看板
```bash
python3 sentinel/run.py --asof YYYY-MM-DD             # 分类→预警/工单→看板→报告
python3 sentinel/run.py --asof YYYY-MM-DD --collect   # 先补采新增竞品与风险关键词
python3 sentinel/workflow.py cases --status 待分配    # 工单查询
python3 sentinel/workflow.py export                   # 导出台账
```
详见 `sentinel/docs/README.md`。

### 周报
```bash
python3 sentinel/briefs.py weekly --ai          # 生成上一周（周一至周日）周报 Word 与企业微信摘要；--send 推送
python3 sentinel/weekly/build.py --asof YYYY-MM-DD --out DIR   # 指定周日生成到 DIR
```

## 数据目录（不入库）
`raw/`、`social/`、`llm/`、`monitor/snapshots/`、`sentinel/data/`、`collectors/ext/data/`、`weekly/` 下的数据文件、`delivery_*/`、报告输出、各类备份目录均为数据或产出，已被 `.gitignore` 排除。

## 采集约束
- 遇到滑块、验证码、风控页或拦截时立即停止该平台本次采集，不识别、不绕过、不在同一次任务里重试；台账记录并通知运维群。
- 登录采集只用**企业采集专用账号**（2026-12-15 起，见 `collectors/ota/README.md`），不使用员工个人账号；扫码后自动核对账号，不一致即退出。
- 不注入反检测脚本、不伪造浏览器指纹、不用代理池、不做字体反混淆；低频采集，每次动作间隔与单次动作数有上限。
- 令牌、账号、会话只保存在本机配置文件、环境变量或会话目录中，不写入代码、日志或报告。
- 某渠道本期没有成功采集时，报告写“未采到”，不写“无新增”或“零负面”。
