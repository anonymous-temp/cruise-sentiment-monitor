# 部署与定时任务（服务器，/srv/cruise-monitor）

内部资料。服务器与其他产品共用：本系统只使用 `/srv/cruise-monitor/` 目录，不动 Docker、nginx 和其他目录；不对外开放端口。

## 目录

| 路径 | 内容 |
|---|---|
| `/srv/cruise-monitor/app` | 代码（由开发机 `deploy/sync.sh` 同步，不在服务器上改代码） |
| `/srv/cruise-monitor/venv` | Python 3.12 独立环境（`deploy/setup_server.sh` 创建） |
| `/srv/cruise-monitor/app/sentinel/data` | 监测库 `sentinel.db`（条目/事件/预警/工单）、采集库 `collect.db`（OTA 评价、TikHub 社媒、热榜、指数、采集台账） |
| `/srv/cruise-monitor/sessions` | OTA 平台登录态（持久化浏览器配置，700 权限） |
| `/srv/cruise-monitor/logs` | 各任务按天的日志 `<任务>-YYYYMMDD.log` |
| `/srv/cruise-monitor/assistant.env` | DeepSeek 密钥（600），dsh 助手与晨报 AI 解读共用 |
| `/srv/cruise-monitor/node`、`dsh-home` | dsh 助手（见 `assistant/README.md`） |

## 首次部署 / 更新

```bash
deploy/sync.sh --secrets "$CRUISE_HOST"          # 开发机：同步代码与本机私密配置（TikHub 令牌、企业微信群机器人等，600 权限）
ssh "$CRUISE_HOST" /srv/cruise-monitor/app/deploy/setup_server.sh      # 服务器：venv 与依赖（幂等）
ssh "$CRUISE_HOST" /srv/cruise-monitor/app/deploy/install_cron.sh      # 服务器：写入定时任务（只改 cruise-monitor 标记段）
```

## 定时任务（北京时间）

| 时间 | 任务 | 内容 |
|---|---|---|
| 每天 07:00、17:00 | `cycle` | TikHub 一档（本品牌+风险词+船名搜索）、热榜、预警事件传播追踪 → 合并 → 引擎 → 预警与工单。两次分别赶在晨报和每日动态之前 |
| 每 2 小时整点 | `watch` | 只看热榜 + 已有一/二级事件的传播追踪 → 合并 → 引擎 → 预警。没有事件时追踪不花钱，热榜约 0.0055 美元/次 |
| 每天 07:30 | `daily` | 携程公开点评（44 条船，不登录）、OTA 登录采集（同程/去哪儿/飞猪/美团/点评）、TikHub 二三档（竞品/行业）、官方账号、百度/抖音指数 → 合并 → 引擎 → 预警 → 看板数据；周一另回看 30 天；最后清理过程文件（日志、待发目录 30 天，dsh 写报告的过程会话 7 天） |
| 每天 08:30 | `morning` | 晨报 → 业务群 |
| 每天 18:00 | `dynamics` | 每日动态 → 业务群 |
| 每周一 09:00 | `weekly` | 周报 markdown + Word 附件 → 业务群 |
| 每 10 分钟 | `retry` | 未送达预警重试，超次数或一级超 15 分钟走升级通道 |
| 每天 20:00 | `keepalive` | OTA 会话保活，快过期时提前推二维码到运维群 |
| 每周日 21:00 | `accounts` | 发现竞品官方账号候选，等待人工核验 |

手动运行：`ssh "$CRUISE_HOST" /srv/cruise-monitor/app/deploy/jobs.sh morning`；一次性长任务：`deploy/bg.sh <名字> <命令…>`（setsid 后台，日志在 logs/）。
每个任务有独占锁；改库的步骤共用一把数据锁。任一步失败会发到运维群并写日志，后续能独立运行的步骤照常执行。

## 推送去向（`sentinel/config/wecom.local.json`，模板见同目录 example）

- `groups.alert`：重大舆情（一级/二级事件、专项盯防、热榜命中），一级 @所有人；
- `groups.business`：晨报、每日动态、周报；
- `groups.ops`：采集运维（登录二维码、断采、任务失败）。

未配置时不发送，消息写到 `sentinel/outbox/`，便于联调。dsh 助手绑定的企业微信智能机器人也可作为推送通道（见 `assistant/README.md`）。

## 数据起点

仓库不含历史数据。新机器从部署当天开始积累；如需延续历史，把原机器的 `reviews.csv`、`fliggy_reviews.csv`、`social/`、`sentinel/data/ext/` 拷到 `app/` 对应位置后重跑 `jobs.sh daily`。
