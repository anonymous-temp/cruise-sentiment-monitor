# 世纪游轮舆情助手（企业微信 / 飞书 · DeepSeek Harness 0.3）

业务同事在企业微信（或飞书）里直接问：“最近 7 天世纪游轮有几条负面？”“这周竞品谁的负面最多？”“把本周周报发我”。
助手只读舆情监测系统的数据库作答，数字全部来自工具查询，查不到就说没有数据。

## 1. 架构

```
企业微信 App ──(智能机器人·长连接 wss://openws.work.weixin.qq.com)──┐
飞书 App ─────(飞书开放平台长连接)─────────────────────────────────┤
                                                                  ▼
            dsh 0.3.0-rc.2（profile cruise，systemd --user，127.0.0.1:18920）
            ├─ IM 组合包 @deepseek-ai/dsh-im-bundle：IM 宿主、机器人页面、飞书/Lark·QQ 平台        【官方】
            ├─ @cruise/dsh-im-connector-wecom：企业微信智能机器人平台（assistant/wecom-im）        【自研】
            ├─ Agent 预设 cruise-analyst：人设 + 时间 + 上下文压缩，无 bash/文件/联网工具      【本仓库配置】
            ├─ MCP 连接 cruise：assistant/mcp/cruise_mcp.py（只读 sqlite，12 个工具）              【自研】
            ├─ @deepseek-ai/dsh-wecom：官方 wecom-cli + 企业微信技能（发消息/文档/日程…）            【官方】
            └─ 模型：DeepSeek API（deepseek-flash，密钥在 /srv/cruise-monitor/assistant.env）
                                                                  │
                         /srv/cruise-monitor/app/sentinel/data/{sentinel.db, collect.db}（只读）
定时推送（晨报/动态/周报）：cron → sentinel/briefs.py --send → 群机器人 webhook，或 assistant/bin/wecom_send.py（wecom-cli）
```

**哪些是 dsh 0.3 官方、哪些是我们自己的代码**

| 部分 | 来源 | 说明 |
|---|---|---|
| 飞书 / Lark 收发（扫码建机器人、IM 宿主、机器人页面） | 官方 `@deepseek-ai/dsh-im-bundle` 0.3.0-rc.2（实验性） | 本 profile 已装好，页面扫码即可 |
| 企业微信**发消息**、文档/日程等技能 | 官方 `@deepseek-ai/dsh-wecom` 0.3.0-rc.2（带 `@wecom/cli` 1.3.4） | 走 HTTPS，不占长连接；README 说“仅 macOS/Windows”已过时，linux-x64 实测可运行 |
| 企业微信**收消息 + 在会话里回答**（智能机器人长连接） | **自研** `assistant/wecom-im`（dsh IM 接入的一个平台插件） | dsh 0.3 的 IM 组合包只有飞书/Lark、QQ（另有 Telegram 适配器），没有企业微信 |
| 舆情数据工具（MCP） | **自研** `assistant/mcp/cruise_mcp.py` | 纯标准库，sqlite 以 `mode=ro` 打开 |
| 人设、预设、启动脚本、systemd 单元 | 本仓库 `assistant/dsh`、`assistant/bin`、`assistant/systemd` | |

两条企业微信通道用**同一个智能机器人**（同一组 BotID / Secret）：收发聊天走长连接（自研插件），定时推送与 Agent 主动发文件走 wecom-cli 的 HTTPS 接口。官方规定一个机器人同一时间只能有一条长连接，wecom-cli 不用长连接，所以两者不冲突。

## 2. 业务同事怎么用（企业微信）

- **单聊**：在企业微信里找到「世纪游轮舆情助手」，直接发问题。
- **群聊**：把机器人拉进群，提问时 **@世纪游轮舆情助手**。没有 @ 的群消息机器人收不到。
- 发出后会先看到「⏳ 正在查询舆情数据，请稍候…」，查完原地变成答案（一般 10–40 秒）。
- 可以问：某品牌近 N 天舆情和负面、某关键词/平台的帖子、风险事件和工单进度、竞品对比、热搜命中、百度/抖音指数、交易平台销量与评分、数据是否最新、晨报/动态/周报全文、把周报 Word 发过来。
- 回答都带统计时间窗和数据截至日期；负面附原文链接；查不到会直接说没有数据。
- 第一次使用如果收到「你暂未开通…」，把消息里的编号发给管理员（见第 4 节第 4 步）。
- 资料仅供内部使用，不要转发到公司外部。

## 3. 服务器上现在的状态

| 项 | 值 |
|---|---|
| 进程 | systemd --user 单元 `cruise-assistant.service`（ubuntu 用户，已开 linger，开机自启）；内存上限 2G，实测约 290MB |
| 端口 | 仅 `127.0.0.1:18920`（dsh Web）；企业微信、飞书都是机器人**主动外连**，不需要公网回调地址、不改 nginx |
| 目录 | `/srv/cruise-monitor/node`（Node v24.24.0，只给 dsh 用）、`/srv/cruise-monitor/dsh`（dsh 0.3.0-rc.2 + pnpm 10.33.0）、`/srv/cruise-monitor/dsh-home`（DSH_HOME：profile、会话、机器人记录、wecom-cli 凭据）、`/srv/cruise-monitor/app/assistant`（本目录的 rsync 副本） |
| 密钥 | `/srv/cruise-monitor/assistant.env`（600）：`DEEPSEEK_API_KEY`，以后再加 `WECOM_BOT_ID` / `WECOM_BOT_SECRET` |
| 白名单 | `/srv/cruise-monitor/assistant-access.json`（目前为空 = 谁都不放行） |
| 日志 | `/srv/cruise-monitor/logs/assistant.log`（登录 Token 已替换为 `<redacted>`） |

**打开 dsh 网页（机器人页面、插件页、对话）**：

```bash
ssh -N -L 18920:127.0.0.1:18920 "$CRUISE_HOST"            # 本机开隧道（保持这个窗口）
ssh "$CRUISE_HOST" /srv/cruise-monitor/app/assistant/bin/web_url.sh   # 取本次进程的登录网址（含 Token，只自己用，别贴到聊天里）
# 在本机浏览器打开打印出来的 http://127.0.0.1:18920/?token=…
```

Token 随进程生成，重启后旧链接作废；用它登录后浏览器 Cookie 默认 30 天有效。

## 4. 接入企业微信：管理员要做的事

需要的凭据只有两样：**BotID** 和 **Secret**（智能机器人「API 模式 · 长连接」页面上的那组，不是回调模式的 Token/EncodingAESKey）。
参考官方文档：[智能机器人长连接](https://developer.work.weixin.qq.com/document/path/101463)、[接收消息](https://developer.work.weixin.qq.com/document/path/100719)、[流式回复](https://developer.work.weixin.qq.com/document/path/101031)、[userid 说明](https://developer.work.weixin.qq.com/document/path/101521)。

1. **建机器人**：企业微信管理后台（或企业微信客户端「工作台 → 智能机器人」）新建智能机器人，名字建议「世纪游轮舆情助手」，可见范围选需要使用的部门/人员。
   建议由**企业超级管理员**创建：否则回调里的用户 id 是加密的 open_userid（也能用，只是白名单里看不出是谁）。
2. **开长连接**：在机器人配置页打开「API 模式」，连接方式选「长连接」，记下 BotID 和 Secret。切换模式会断开现有连接。
3. **把凭据交给系统**（不要发在聊天里），二选一：
   - **推荐：写进服务器的密钥文件**
     ```bash
     ssh "$CRUISE_HOST"
     nano /srv/cruise-monitor/assistant.env        # 追加三行：
     #   WECOM_BOT_ID=<BotID>
     #   WECOM_BOT_SECRET=<Secret>
     #   WECOM_BOT_NAME=世纪游轮舆情助手            # 机器人在企业微信里的名字，用来去掉群里的 “@名字”
     /srv/cruise-monitor/app/assistant/bin/stop.sh && /srv/cruise-monitor/app/assistant/bin/start.sh
     /srv/cruise-monitor/app/assistant/bin/wecom_bind_cli.sh     # 让 wecom-cli（推送通道）绑定同一个机器人
     ```
     重启后插件自动在 dsh 里建好机器人，并绑定 Agent「世纪游轮舆情助手」+ deepseek-flash + 只放行 MCP 和 IM 工具。
   - **或者在网页里填**：打开 dsh 网页 → 侧边栏「机器人」→ 添加机器人 → 平台选 `wecom` → 用已有凭据：应用 ID 填 BotID、密钥填 Secret；
     Agent 预设选「世纪游轮舆情助手」，模型 `deepseek-flash`，工作目录 `/srv/cruise-monitor/dsh-home/workdir`。
     推送通道：插件页「企业微信」→ 连接 → 用企业微信扫码（扫码时选**同一个**机器人；如果只能新建，就改用上面的 `wecom_bind_cli.sh`）。
4. **开通使用人**：编辑 `/srv/cruise-monitor/assistant-access.json`，保存即生效（不用重启）：
   ```json
   { "users": ["ZhangSan", "wmXXXXXXXX"], "chats": ["wrXXXXXXXX"] }
   ```
   `users` = 允许提问的人（单聊、群聊都算）；`chats` = 允许的群（群里任何成员 @ 机器人都回答）；写 `"*"` 表示全部放行。
   不知道编号？让同事先给机器人发一句话，机器人会回复他的编号（群里还会附上群编号）。
   网页「机器人」页面里该机器人的「谁可以与它对话」保持「所有人」，名单以这个文件为准。
5. **拉进群**：在业务群的群设置里添加这个智能机器人（菜单名以企业微信客户端为准），再把群编号加进 `chats`。
6. **自检**：`/srv/cruise-monitor/app/assistant/bin/status.sh`（单元 active、端口监听、wecom-cli authorized），网页「机器人」页面该机器人显示运行中；然后在企业微信里问一句。

官方限制（会影响体验）：回复在收到消息 24 小时内有效；每个会话 30 条/分钟、1000 条/小时（回复和主动推送合计）；
主动推送要求对方先给机器人发过消息；流式消息开始后 10 分钟内必须结束（超过 9 分钟插件会先结束占位并说明稍后单独发送）；
markdown 单条最多 20480 字节（插件自动分条）；文件 ≤20MB、图片 ≤10MB。

## 5. 接入飞书

飞书用的是 dsh 官方平台，本 profile 已加载（实测机器人平台列表为 `wecom`、`qq`、`lark`）。

1. 按第 3 节开隧道、登录网页 → 侧边栏「机器人」→ 添加机器人 → 平台选「飞书 / Lark」，产品选「飞书」。
2. 名称填「世纪游轮舆情助手」；Agent：预设「世纪游轮舆情助手」、模型 `deepseek-flash`、工作目录 `/srv/cruise-monitor/dsh-home/workdir`。
3. 连接方式选「扫码创建（推荐）」，用飞书 App 扫页面上的二维码，按提示创建应用（权限和事件订阅由 dsh 自动申请）。
4. 默认「仅我」能对话；要给业务同事用，编辑机器人改成「所有人」，并在飞书管理后台把该应用的**可用范围**限定为业务部门（页面不支持逐人名单）。
5. 「检查配置」会列出应用还缺的权限、发布步骤和处理链接。

## 6. 运维

```bash
B=/srv/cruise-monitor/app/assistant/bin
$B/status.sh                                   # 状态总览（不打印密钥）
$B/stop.sh ; $B/start.sh                       # 停 / 起（装了 systemd 单元时自动改用 systemctl --user）
export XDG_RUNTIME_DIR=/run/user/$(id -u); systemctl --user status cruise-assistant   # 非交互 ssh 需先设 XDG_RUNTIME_DIR
tail -f /srv/cruise-monitor/logs/assistant.log
$B/ask.sh "最近7天世纪游轮有几条负面？"             # 不经 IM 直接问一次（headless；加 --json 看工具调用）
python3 $B/../mcp/fixture.py /srv/cruise-monitor/dsh-home/fixture && CRUISE_ROOT=/srv/cruise-monitor/dsh-home/fixture $B/ask.sh "..."   # 用合成测试数据问（问完删掉 fixture 目录）
python3 $B/usage.py /srv/cruise-monitor/dsh-home/sessions          # DeepSeek token 用量合计
```

**首次安装 / 重装**（幂等，可重复执行）：在本机把仓库同步到服务器（只同步 assistant 目录），再跑安装脚本：

```bash
rsync -a --delete --exclude node_modules --exclude __pycache__ repo/assistant/ "$CRUISE_HOST":/srv/cruise-monitor/app/assistant/
ssh "$CRUISE_HOST" /srv/cruise-monitor/app/assistant/bin/install_dsh.sh      # Node 24.24.0 → dsh/pnpm → profile（含 IM 组合包、dsh-wecom、自研插件）
ssh "$CRUISE_HOST" /srv/cruise-monitor/app/assistant/bin/install_service.sh  # 链接并启用 systemd --user 单元
```

**更新代码**：同上 rsync 后执行 `setup_profile.sh`（自研插件内容有变会自动重装）再 `stop.sh && start.sh`。

**升级 dsh**：改 `bin/env.sh` 里的 `DSH_VERSION`（0.3.0 正式版发布后改成 `0.3.0`），执行 `install_dsh.sh`（同时把 IM 组合包和 dsh-wecom 升到同一版本），再重启。dsh 0.3 的 IM 属实验性功能，升级后先跑一遍第 7 节的自测。

**定时推送接口（给 sentinel/push.py 用，不经过大模型）**：

```bash
python3 /srv/cruise-monitor/app/assistant/bin/wecom_send.py --to "name:舆情值班群" --markdown-file brief.md
python3 /srv/cruise-monitor/app/assistant/bin/wecom_send.py --to me --file /path/周报.docx
python3 /srv/cruise-monitor/app/assistant/bin/wecom_send.py --list          # 当前可发送的会话（名称/类型/时间）
```
`--to` 取 `me`（绑定机器人的授权人本人）、`name:<会话名>`（在 `wecom-cli message aibot sessions list` 里精确匹配）或 `chat:<chat_id>`。
输出一行 JSON；退出码 0 成功、2 wecom-cli 未授权或不可用、3 找不到会话、4 发送失败、5 参数错误。只能发给机器人最近有往来的会话（官方限制）。

## 7. 测试

| 测试 | 命令 | 说明 |
|---|---|---|
| MCP 工具（13 项） | `python3 -m unittest discover -s assistant/mcp/tests` | 合成 sqlite 夹具（`mcp/fixture.py`）+ stdio 握手 |
| 企业微信插件（20 项） | 在 profile 的安装副本里：`cd $DSH_HOME/profiles/cruise/node_modules/@cruise/dsh-im-connector-wecom && node --test test/*.test.js` | 本地模拟长连接服务（`test/mock-server.js`）：订阅/心跳/回执/串行/重连/被踢/鉴权失败；真实 im-core 下的入站、白名单、占位流、三种回复路由、分片上传、限流重试、im-core 一致性检查 |
| 推送脚本（4 项） | `python3 -m unittest discover -s assistant/tests` | 假 wecom-cli 校验调用序列 |
| IM 端到端 | `bin/e2e_im.sh` | 另起临时 dsh 实例（端口 18921）连模拟企业微信，真实 Agent + MCP + DeepSeek 回答三条消息；会用少量 token |

## 8. 数据工具（MCP `cruise`，全部只读）

| 工具 | 用途 |
|---|---|
| brand_overview | 品牌近 N 天：总量、正/负/中性、负面占比、平台分布、负面类别、风险条数、最需关注的 5 条负面、活跃事件 |
| search_items / item_detail | 按关键词、品牌、平台、情感、类别、日期检索明细；看单条全文 |
| list_events / list_cases | 归并后的风险事件（含工单进度）；处置工单与最近处理记录 |
| competitor_compare | 世纪 vs 10 个竞品船系：条数、负面、占比、互动、星级、主要负面类别 |
| collection_status | 各平台数据截至日期、采集任务最近状态与错误、热榜/指数/TikHub 情况 |
| hotlist_hits / index_trend / ota_snapshot | 热榜命中；百度/抖音指数趋势；交易平台商品快照与近 30 天点评 |
| brief | 调 `sentinel/briefs.py <morning|daily|weekly> --format json`，与每日推送同口径 |
| report_files | 列出 `sentinel/reports` 下已生成的报告文件，配合 `im_send_file` 发送 |

数据根目录由 `CRUISE_ROOT` 决定（默认 `/srv/cruise-monitor/app`）。真实数据部署到 `app/sentinel/data` 之前，工具会返回 `missing`，助手会如实说“暂无数据”。

## 9. 限制与注意

- dsh 0.3.0-rc.2 不是正式版，IM 功能官方标注为实验性。
- dsh 的 IM 设计是**每个机器人一个调度会话**，所有单聊/群聊共用一段对话历史（自动压缩）。人设要求不在会话之间串信息，但不是硬隔离；需要严格隔离时为不同部门建不同机器人。
- 企业微信用户发来的图片、文件只显示为“[图片]/[文件]”，助手不读取内容；语音由企业微信转成文字后照常回答。
- 同一个机器人不能再被别的程序（如其他 AI 客户端）用长连接接入，否则会互相“踢下线”；被踢后插件停在离线状态，需要重启助手。
- 网页「检查配置」对企业微信机器人只报告当前连接状态（另开连接检查会把正在用的连接踢掉）。
- 定时任务：晨报/动态/周报由 cron + `sentinel/briefs.py --send` 负责（确定性、不依赖大模型）；“AI 解读”用 `briefs.py --ai`（带数字校验）。dsh 的 schedule 子系统本 profile 没有启用。
- 飞书机器人页面只有「仅我 / 所有人」两档，按人限制请用飞书后台的应用可用范围。
- 业务助手预设没有 bash、文件、联网工具，只能用只读数据工具和 IM 工具；网页里的「标准」预设仍有完整工具（含 wecom 技能），只给管理员用。

## 10. 文件

```
assistant/
  README.md
  bin/        env.sh install_node.sh install_dsh.sh setup_profile.sh run.sh start.sh stop.sh status.sh web_url.sh
              install_service.sh wecom_bind_cli.sh wecom_send.py ask.sh e2e_im.sh usage.py
  dsh/        cruise.patch.yml（MCP + 预设） cruise-im.patch.yml（企业微信平台） ask.patch.yml（headless 自测） persona.md（人设）
  mcp/        cruise_mcp.py fixture.py tests/test_cruise_mcp.py
  wecom-im/   package.json src/{index,platform,bot,connection,decode,access,markdown,mode}.js test/*
  systemd/    cruise-assistant.service
  tests/      test_wecom_send.py
```
