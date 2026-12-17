# OTA 登录采集（同程 / 去哪儿 / 飞猪 / 美团 / 大众点评）

内部资料。用**采集专用的企业账号**保持登录态，按日增量采集评价，结果进入舆情引擎；尽量做到无人值守。

## 一、工作方式

```
定时任务 ──► run_ota.py daily
              │  每个平台：加锁打开持久化 Chrome 配置（登录态在 ~/.cruise_monitor/sessions/<平台>/）
              │  ① 登录检查：cookie 有效 → 继续；失效 → 自动恢复（见第三节）
              │  ② 发现对象：搜索结果 + targets.yaml 人工映射（商品/船/门店 → 品牌、船、是否自营、有效期）
              │  ③ 增量采集：按时间倒序翻页，回看 since-days（默认 7 天）；本品牌优先，竞品按日期轮换顺序
              │  ④ 入库：sentinel/data/collect.db，每个对象一个事务；评价按“平台+原生评价ID”存，
              │          内容/评分/商家回复/追评任一变化记一个新版本（review_versions），不覆盖历史
              │  ⑤ 台账：runs / run_objects 记录 成功有新增·成功无新增·部分覆盖·登录失效·遇验证·结构变化·异常
              │  ⑥ 导出：sentinel/data/ext/ota_<平台>.csv
              └► --pipeline：merge_ext → engine（含专项盯防）→ workflow sync（预警、工单）
```

页面由浏览器正常打开，接口签名由页面自己完成，采集器只读取页面收到的数据。**不注入反检测脚本、不伪造指纹、不识别或拖动滑块、不用代理池、不做字体反混淆。**出现滑块、验证码或风控页时立即停止该平台本次采集，台账记“遇到验证·已停止”，运维群收到通知；其他平台照常运行。

## 二、首次部署

1. 依赖：`pip install -r requirements.txt`（playwright、pandas、PyYAML、requests）；Chrome 装在 `/usr/bin/google-chrome`（或设 `CRUISE_CHROME`）。
2. 账号：每个平台注册一个**企业采集专用账号**（企业实名手机卡），不用员工个人账号。
   2026-12-15 实测各平台注册页：**都不支持纯邮箱注册**，均要手机号＋短信验证码（多数“验证即自动注册”）。
   淘宝企业账号注册页要“账号名＋邮箱（作登录名）＋手机号＋密码”，并同步创建支付宝企业账号，仍需手机号；百度要“用户名＋手机号＋密码＋短信码”。
   同程注册页预载拼图滑块；境外 IP 下美团注册页 403、抖音首页直接出验证页。
   **最省事的做法**：用采集专用手机卡在各 App 上用“验证码登录”完成注册（约 1 分钟/个），再执行第 4 步扫码，把登录态交给服务器。不使用接码平台或虚拟号。
3. 本机配置：复制 `config/ota.local.example.json` 为 `config/ota.local.json`（已被 .gitignore 排除，`chmod 600`），填：
   - `wecom_ops_webhook`：**采集运维群**机器人（只放负责扫码的同事，不要用业务预警群）；
   - `accounts.<平台>.expected_name`：采集账号昵称。扫码后核对，不一致（有人用个人号扫了）自动退出并提醒；
   - `sms_provider`（可选，见第三节）。
4. 首次登录：`python3 collectors/ota/run_ota.py login --platform meituan`，运维群收到二维码，用采集账号的 App 扫码确认。五个平台各做一次。
5. 映射：先跑一次 `crawl`，`collect.db` 的 `targets` 表会列出发现的全部商品/门店及自动识别的品牌。把确认过的写进 `config/targets.yaml` 的 `mapping`（带 `valid_from`/`valid_to`），尤其是**自营 vs 代销**（`self_operated`）和**码头/停车场类门店**。没映射、标题也认不出品牌的对象不采评价，等人工补映射。

## 三、怎么把人工介入降到最少

| 环节 | 做法 | 需要人做的事 |
|---|---|---|
| 会话保持 | 持久化浏览器配置，cookie 和本地存储跨次复用；每天 20:00 `keepalive` 打开一次首页让滚动续期的 cookie 刷新 | 无 |
| 提前续期 | `keepalive` 发现会话剩余天数 < `renew_warn_days`（默认 3 天）就提前走恢复流程，避开早上 08:00 的采集 | 偶尔扫一次码 |
| 自动重登（短信） | 配置 `sms_provider` 后，会话失效时自动填手机号、点发送、从短信转发源读验证码、提交。短信转发源可以是采集手机卡所在安卓机上的短信转发 App（HTTP 推到内网）、短信猫，或写文件 | 无（前提：平台在发送验证码时没弹滑块） |
| 扫码兜底 | 短信不可用或平台要求时，自动截取登录页二维码发到运维群，二维码过期自动刷新重发（最多 3 次，总等待 15 分钟） | 用采集账号 App 扫一下 |
| 账号核对 | 登录后读取昵称与 `expected_name` 比对，不一致清空会话 | 无 |
| 遇到滑块/验证 | 停止，不绕过；运维群通知；下次定时任务自动再试 | 若连续多日出现，降低频率或缩小范围 |
| 页面改版 | 连续 3 个对象解析失败 → 台账“页面结构变化”，运维群通知 | 开发者更新 `platforms/<平台>.py` |

短信转发源接口（`ota.local.json` → `sms_provider`，三选一）：

```json
{"type": "http", "url": "http://127.0.0.1:8765/sms?since={since}&platform={platform}", "regex": "验证码[^0-9]{0,8}(\\d{4,6})"}
{"type": "file", "path": "/var/lib/sms/inbox.txt"}      // 每行：<unix秒>\t<短信全文>
{"type": "cmd",  "cmd": "termux-sms-list -l 3"}
```

## 四、定时任务（北京时间）

```cron
# OTA 日采 + 立即跑引擎与预警
0 8 * * *   cd /workspace/cruise_monitor && python3 collectors/ota/run_ota.py daily --pipeline --since-days 7 >> logs_ota/daily.log 2>&1
# 每周一核对 30 天内的追评、修改与商家回复
0 7 * * 1   cd /workspace/cruise_monitor && python3 collectors/ota/run_ota.py crawl --since-days 30 >> logs_ota/weekly.log 2>&1
# 会话保活（剩余天数不足时提前推送二维码）
0 20 * * *  cd /workspace/cruise_monitor && python3 collectors/ota/run_ota.py keepalive >> logs_ota/keepalive.log 2>&1
# 预警送达重试（失败的企业微信消息按退避重试，一级超 15 分钟未送达升级）
*/10 * * * * cd /workspace/cruise_monitor && python3 sentinel/workflow.py retry >> logs_ota/retry.log 2>&1
```

风险关键词（社媒）仍按 `scripts/monitor_social_llm.py` 每 2 小时采集；OTA 每日一次。L1 的“发现后 15 分钟推送”指**采到之后**的时效，内容发布到被采到的延迟取决于上面的频率。

## 五、命令

```bash
python3 collectors/ota/run_ota.py health                 # 各平台登录态、会话剩余天数、最近一次采集状态
python3 collectors/ota/run_ota.py crawl --platforms tongcheng --since-days 7 [--budget 100] [--only 182,183] [--headful]
python3 collectors/ota/run_ota.py export                 # 从采集库重建 ext CSV
sqlite3 sentinel/data/collect.db "select platform,status,started_at,done_objects||'/'||expected_objects,new_rows,error from runs order by started_at desc limit 20"
```

## 六、数据口径

- **评分**：`rating_raw` 存平台原值，`rating_scale` 标口径（`5star`、`10point`、`tc_flag`=同程 1/2/3 标志位）。只有真实星级换算到 `rating_5` 并进入“平均评分”；标志位只用于情感判断。
- **重复**：同一平台按原生评价 ID 去重；美团与大众点评双端展示的同一条评价，有关联 ID 时只算一个独立来源（`native_link_id`），风险升级不重复计数。
- **同程**按船共用点评池：以船为对象，不把某个产品标题或航次当作评价事实。
- **去哪儿**经营数据存 `product_snapshots`（价格、累计/90 天/15 天销量），同一商品同一天同一出发地只存一份，多个搜索词命中只合并查询词；15 天滚动值只能看快照，不能逐日相加。
- **隐私**：不保存昵称、头像、手机号；昵称只存不可逆摘要（用于同一作者识别）。原始响应留在本机 `collectors/ota/data/`，不入库。
- **台账**：报告和看板读 `runs`，某渠道本期没有成功采集时写“未采到”，不写“无新增”或“零负面”。

## 七、法律与平台规则提示

自动登录与采集可能违反平台用户协议；对平台技术措施的规避会显著提高法律风险，所以本模块遇到验证即停、只用企业自有账号、低频（每次动作间隔 4–15 秒、单次动作有上限）、只采与本品牌及竞品相关的公开评价。如平台提出异议或要求停止，请停止对应平台的定时任务，转向平台官方的数据合作渠道（见 `monitor-review` 第 2 节）。
