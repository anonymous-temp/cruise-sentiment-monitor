# TikHub 社媒采集（主路径）

经 TikHub 第三方接口采集 8 个社媒平台的品牌/竞品/行业内容，供 `sentinel/engine.py` 舆情识别与预警使用。
旧版 `collectors/ext/tikhub_collect.py` 保留为备用，两者写同名 CSV，**只调度本目录的新版**。

## 采集什么

| 能力 | 平台 | 接口（TikHub） |
|---|---|---|
| 关键词搜索 | 抖音 / 小红书 / 快手 / 微博 / B站 / 知乎 / 视频号 / 公众号 | douyin/search/fetch_video_search_v2、xiaohongshu/app_v2/search_notes、kuaishou/app/search_video_v2、weibo/web_v2/fetch_advanced_search（timescope 时间窗）、bilibili/web/fetch_general_search（发布时间窗）、zhihu/web/fetch_article_search_v3、wechat_search/v2/fetch_search_videos、wechat_search/v2/fetch_search（文章垂类） |
| 一级评论 | 同上 | 抖音 web/fetch_video_comments、小红书 get_note_comments、快手 fetch_video_comment、微博 fetch_post_comments、B站 fetch_video_comments、知乎 fetch_comment_v5（仅回答）、视频号 fetch_video_detail→fetch_video_comments、公众号 fetch_article_comments |
| 公众号阅读数 | 公众号 | wechat_mp/v2/fetch_article_stats（阅读/点赞/在看/分享/收藏） |
| 热榜 | 抖音热搜、抖音搜索热榜、微博完整热搜(50)、知乎热榜、快手热榜 | 每次 tier1 运行顺带执行，约 0.0055 美元/次 |
| 传播追踪 | 抖音（批量）、快手（批量）、微博、B站、公众号、小红书（仅一级） | fetch_multi_video_statistics、fetch_videos_batch、weibo/app/fetch_status_detail、fetch_one_video、fetch_article_stats、get_note_detail |
| 官方账号 | 抖音、微博、小红书、快手、B站、公众号、视频号 | 用户搜索 + 资料页（发现）；账号作品列表（抓取） |
| 抖音指数扩展 | 抖音 | 关联词（周）、人群画像、品牌库探测（`collectors/index/douyin_index_extras.py`） |
| 小红书蒲公英兜底 | 小红书 | `xiaohongshu/pgy/get_content_square`、`get_note_detail`、`get_note_comments`（app_v2 全失败时自动切换） |
| 每日信号指标 | 小红书 / 抖音 / 微博 | `pgy/get_keyword_stat` + `get_keyword_daily`、`web_v3/fetch_search_suggest`、`douyin/index/fetch_item_sug`、`weibo/web_v2/fetch_topic_search` |

- **只拉值得的评论**：帖子命中监测品牌/船名，或“风险词 + 游轮语境”才拉；每平台每次 ≤6 帖（视频号/公众号各 ≤2），同帖 24 小时内不重拉（评论数涨 30% 以上除外）。
- **增量**：每个查询按时间窗（tier1 48 小时，tier2/3 8 天）过滤，结果翻出时间窗即停；同一（平台,查询词）未到期不重复采；与查询词、品牌、游轮语境都不沾边的结果丢弃（微博搜索结果少时会混入无关热门微博）。
- **输出**：`sentinel/data/ext/tikhub_<平台>.csv`（merge_ext 列 + account_type/version/native_id 等附加列；item_id 与旧版算法相同，评论带 parent_id、parent_text）；原始存档在 `sentinel/data/collect.db` 的 `social_items`（first_seen/last_seen/version），互动历史 `social_engagement`，热榜 `hotlist_snapshots`，计费流水 `tikhub_calls`，台账 `runs`（“TikHub·抖音”等，状态 ok_new / ok_no_new / partial / error，detail 里有 spend_usd）。
- **隐私**：普通用户昵称只存 12 位摘要（与 OTA 采集同算法）；机构认证账号、公众号、官方账号保留公开名称；官方账号作者名写成“XX（官方）”，engine 识别为“官方”。

## 命令

```bash
python3 collectors/tikhub/run_tikhub.py plan [--write]            # 查询计划与费用估算；--write 依 entities.yaml 重新生成 config/queries.yaml
python3 collectors/tikhub/run_tikhub.py run --tier 1              # 本品牌+风险词（含热榜）
python3 collectors/tikhub/run_tikhub.py run --tier 2              # 竞品品牌/船名
python3 collectors/tikhub/run_tikhub.py run --tier 3              # 行业词
python3 collectors/tikhub/run_tikhub.py run --tier 1 --dry-run    # 演练：不发请求，按计划估算花费
python3 collectors/tikhub/run_tikhub.py track                     # 预警事件原帖互动数刷新（默认 sentinel.db 近7天 L1/L2）
python3 collectors/tikhub/run_tikhub.py accounts discover|fetch   # 官方账号发现 / 抓取
python3 collectors/tikhub/run_tikhub.py signals [--keywords ...] [--dry-run]  # 每日信号：小红书关键词指数、小红书/抖音联想词、微博话题
python3 collectors/tikhub/run_tikhub.py index-extras --brands-probe
python3 collectors/tikhub/run_tikhub.py prices refresh            # 刷新 config/prices.json（公开价目，免令牌）
python3 collectors/tikhub/run_tikhub.py export | usage | hits     # 重建 CSV / 账户今日用量 / 热榜命中
python3 -m pytest -q collectors/tikhub/tests                     # 离线测试
```

令牌：环境变量 `TIKHUB_API_TOKEN`，或 `monitor/api_docs/api_config.local.json` 的 `tikhub.token`（不入库、不打印）。

## 定时（北京时间，crontab 里写 `CRON_TZ=Asia/Shanghai`）

```
0 7,17 * * *  run_tikhub.py run --tier 1          # 每天两次：本品牌+风险词+船名 + 热榜（2026-12-16 起，原为每 2 小时）
0 */2 * * *   run_tikhub.py hotlist && run_tikhub.py track   # 每 2 小时：热榜 + 未结案 L1/L2 事件原帖（无事件时不花钱）
30 7 * * *    run_tikhub.py run --tier 2 && run_tikhub.py run --tier 3
0 6 * * 1     run_tikhub.py accounts discover && run_tikhub.py accounts fetch     # 每周一
30 8 * * 1    run_tikhub.py index-extras --brands-probe                           # 每周一（关联词按自然周）
```
采集后照常执行 `collectors/ext/merge_ext.py` → `sentinel/engine.py run`。

## 费用（2026-12-15 价目，美元）

搜索 0.01/次（抖音、小红书、快手、视频号、公众号），0.001/次（微博、B站、知乎）；评论 0.001（小红书/视频号/公众号 0.01）；
视频号评论要先查详情（再 0.01）；公众号阅读数 0.01/篇；抖音批量互动 0.025/批、快手 0.04/批、小红书详情 0.01/条。
`plan` 命令按计划估算约 **3.5 美元/天**（tier1 1.5、tier2 1.3、tier3 0.16、评论约 0.15、热榜 0.07、公众号阅读数 0.12、追踪约 0.15），偏高；
按 2026-12-16 实测折算约 2.5 美元/天。原来 tier1 每 2 小时一次时实测约 5 美元/天。
上限：单次 tier1 1 美元、每日合计 4 美元（`config/settings.yaml`），到顶即停、台账记 partial。

## 小红书蒲公英兜底与每日信号（`signals`）

### 1. 小红书蒲公英兜底（`xhs_pgy_fallback`）
- 当 `run --tier ...` 执行期间，小红书 `app_v2/search_notes` 本轮所有查询均因 HTTP 400 / `RequestFailed` 失败时，自动切换至蒲公英接口（受 `config/settings.yaml` 的 `xhs_pgy_fallback.enabled` 与预算上限控制）：
  - 用该档的品牌/船名/行业词按逗号拼接 `search_word`（默认每批 ≤5 词，`words_per_call` 可调），调用 `pgy/get_content_square` 抓取近 7 日热门笔记（每批最多翻 3 页，`max_pages` 可调）；
  - 对首次入库的新笔记调用 `pgy/get_note_detail` 补全正文与发布时间（单次上限 `max_detail_per_run`）；
  - 对命中本品牌或风险词的笔记调用 `pgy/get_note_comments` 拉取精选评论（单次上限 `max_comments_per_run`）；
  - 产出与现有小红书帖子/评论完全同构（`platform="xhs"`、`make_post`/`make_comment`），继续写入 `social_items` 并导出 `tikhub_xhs.csv`，下游 `merge_ext` → `sentinel/engine.py` 无需修改；运行结果与台账记 `fallback="pgy"` 与条数。

### 2. 每日信号采集（`run_tikhub.py signals`）
```bash
python3 collectors/tikhub/run_tikhub.py signals                          # 按 settings.yaml 默认词表（3 个核心/行业词 + 10 家竞品品牌词）
python3 collectors/tikhub/run_tikhub.py signals --keywords 世纪游轮,三峡游轮
python3 collectors/tikhub/run_tikhub.py signals --budget-usd 0.8 --dry-run
```
- **入库表**（均在 `collect.db`，`CREATE TABLE IF NOT EXISTS`，同日重跑幂等）：
  - `index_daily`（复用 `collectors/index` 表结构，`provider="xhs_pgy"`，`platform="小红书"`，中文指标名：`小红书搜索指数`、`小红书笔记数`、`小红书创作人数`、`小红书曝光量`、`小红书阅读量`、`小红书互动量`、各 30 日环比及 `小红书分享数`/`小红书关注数`）；
  - `search_suggest`（`date, platform, keyword, rank, suggestion, collected_at`）：小红书与抖音搜索联想词；
  - `topic_stats`（`date, platform, topic, read_count, discuss_count, keyword, url, collected_at`）：微博话题阅读量与讨论量。
- **费用估算**：默认 13 个关键词每天运行 1 次，共 65 次调用（`get_keyword_stat` 13×0.02 + `get_keyword_daily` 13×0.02 + 小红书联想词 13×0.01 + 抖音联想词 13×0.001 + 微博话题 13×0.001），合计约 **0.68 美元/天**（`signals.daily_budget_usd: 0.8` 兜底）。

## 官方账号核验

1. `accounts discover` 把每个品牌每个平台的候选写进 `config/accounts.yaml`（账号名、认证主体、粉丝数、自动得分），一律 `verified: false`；
2. 人工打开平台核对后：是官方号 → 改 `verified: true`；不是 → 加 `disabled: true`；
3. 某品牌某平台有 `verified: true` 的只抓这些；还没人核的，只抓得分 ≥0.6 的第一名（`auto: true`），帖子同样标“官方”。重跑 discover 会保留人工字段。

## 注意

- 数据经 TikHub 第三方中转，口径与平台官方不同，可能有延迟、缺漏或个别接口临时失败（2026-12-15 实测：小红书搜索间歇性返回 400，不扣费；微博高级搜索结果的互动数恒为 0，需靠追踪刷新；快手搜索只有相关度排序，新帖很少；知乎评论接口只支持回答）。
- 抖音指数扩展是第三方转出的“抖音热度”，不是抖音官方指数，展示时注明“第三方”。
- 仅采集公开可见内容、仅用于内部舆情监测，需遵守平台用户协议与《个人信息保护法》，不得对外公开个人信息。
