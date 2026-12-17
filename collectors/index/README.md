# 搜索指数采集（百度指数 / 抖音指数）运行说明

给品牌力分析的“搜索指数”列提供数据：每天自动采集，结果进 `sentinel/data/collect.db` 的 `index_daily` 表，
并导出 `sentinel/data/index_daily.csv`。分析侧用 `index_store.load_index_daily()` / `period_summary()` 读取。

## 采集方式（自动选择）

| 平台 | 优先 | 否则 | provider 标签 |
|---|---|---|---|
| 百度指数 | 官方商业 API（配置了 `baidu_api` 账号+令牌） | index.baidu.com 登录会话 | `baidu_api` / `baidu_web` |
| 抖音指数 | TikHub（配置了 TikHub 令牌） | 抖音指数（原巨量算数）登录会话 | `tikhub` / `juliang_web` |

- **百度官方 API**（百度营销 IndexApiService，按“配额”付费）：`checkKeywords`（免费）→ `createTask`（冻结配额）→ `getResult` 轮询 → 下载结果文件。
  已提交的付费任务记在 `index_api_tasks` 表：中断后重跑只续轮询，**不会重复提交**；库里该时间段已齐的词不再提交（同日重跑不花配额）。
  令牌 24 小时有效，每次运行自动续期；超过 24 小时没续上，需到百度指数官网 API 页手动取新令牌填入配置。
  首次配置后先跑 `selftest`（文档给出的免配额联调组合）确认账号可用。
- **百度网页会话**：每个关键词打开一次趋势页（近 30 天），只读页面自己发出的接口响应，用页面同时取到的 ptbk 表还原数字（页面正常显示就是这么做的）。
  不直接调接口：实测不经页面直接请求会被判“异常访问”（status 10018），遇到即停止当天采集。
- **抖音指数网页会话**：巨量算数已升级为“抖音指数”，在抖音创作者中心里，用抖音账号扫码登录。
  2026-12-15 实测接口响应是密文、由前端混淆代码解密，页面不单独下发解密表；本采集**不逆向**，遇到密文即停止并在台账记“页面结构变化”。
  因此目前抖音侧实际可用的是 TikHub；若要官方口径，需要采购抖音/巨量官方数据服务后再接入。
- **TikHub**：`/api/v1/douyin/index/fetch_multi_keyword_hot_trend`，0.003 美元/次（不能用免费额度），每次 5 个词，10 个词每天约 0.006 美元；
  单次运行受 `--budget-usd` 上限约束（默认 0.05）。

## 配置

- 关键词：`config/keywords.yaml`（关键词 → 品牌；行业词记“行业”）。禁止裸词“世纪/梦想/荣耀”。
- 私密配置：复制 `config/index.local.example.json` 为 `config/index.local.json`（不入库）：
  - `baidu_api.userName / accessToken`：百度指数 API；
  - `tikhub.token`：也可沿用 `monitor/api_docs/api_config.local.json` 的 `tikhub.token` 或环境变量 `TIKHUB_API_TOKEN`；
  - `douyin_method: web` 可强制抖音走网页。
- 登录参数：`collectors/ota/config/platforms.yaml` 的 `baidu_index` / `juliang` 段；会话保存在 `~/.cruise_monitor/sessions/<平台>/`。
- 请使用公司采集专用的百度账号 / 抖音账号；扫码通知发到采集运维群（与 OTA 采集共用 `collectors/ota/notify.py`）。

## 命令

```bash
python3 collectors/index/run_index.py crawl --provider all --days 30        # 日常采集（写台账、导出 CSV）
python3 collectors/index/run_index.py login --provider baidu                # 首次登录：二维码推到运维群，用专用账号扫码
python3 collectors/index/run_index.py keepalive                             # 会话续期，快过期时提前推二维码
python3 collectors/index/run_index.py health --no-browser                   # 方式、令牌、未完成任务、最近一次采集状态
python3 collectors/index/run_index.py tasks                                 # 百度 API 付费任务记录（--abandon 人工放弃）
python3 collectors/index/run_index.py selftest --provider baidu             # 免配额核验百度 API 账号
python3 -m pytest -q collectors/index/tests                                 # 离线测试
```

## 定时（北京时间）

- 每天 09:00：`crawl --provider all --days 30`，采 T-1（截止昨天）的数据，窗口重叠 30 天，平台回补的数值会覆盖更新。
  百度指数页面写明“数据每天 12~16 时更新”，09:00 时百度往往只到 T-2，T-1 会在次日运行时补上（需要当天就有可加一次 17:00 运行）。
- 每天 20:00：`keepalive`（避开早上采集时段处理扫码）。

## 数据口径与注意事项

- 表 `index_daily` 主键 (date, provider, metric, keyword, region, device)；`status` = ok / not_indexed（平台未收录）/ missing（当天无数据或未采到）。
  **未收录、缺失一律为空值，绝不写 0**；已收录词当天真实为 0 的保留 0。已有的 ok 不会被之后一次失败覆盖。
- **不同关键词的指数不能相加**（各词单独计算），品牌层面请选代表词或并列展示；百度和抖音、官方和第三方也不能混算。
- 基期为 0 或缺失时**不计算增长率**（`index_store.growth_rate()` 返回空），报告写“基期无数据”。
- TikHub 数据是第三方转出的“抖音热度”，不是抖音官方指数，展示时须注明“第三方”（provider=tikhub，method_version 里也有标注）。
- 设备：百度网页 all/pc/wise 三条都存；百度 API 默认只取 all（PC+移动，最省配额），分端改 `keywords.yaml` 的 `api_devices: [pc, mobile]`。
- 地域：目前只采全国。
- 遇到验证码/滑块/“异常访问”页：立即停止该平台本次采集，台账记“遇到验证·已停止”，不识别、不绕过、不重试。
- 原始响应、结果文件、令牌续期记录在 `collectors/index/data/`（不入库），解析出错时据此复查。

## 尚未用真实账号核验的部分

- 百度 API：结果文件的具体格式（文档未写，解析器兼容 zip 内 csv/xlsx/json、长表/宽表，首个真实文件到手后需核对一次）。
- 百度网页：登录 cookie（按 BDUSS 判断）、登录后 SearchApi/FeedSearchApi 的实际字段、未收录词的页面表现、非 30 天时间段的切换。
- 抖音指数网页：登录后关键词页的地址与响应是否仍为密文；TikHub 响应 `data` 内部字段名（文档未列出，解析器按“关键词 + 日序列”宽容识别）。
