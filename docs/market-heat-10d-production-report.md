# MARKET-HEAT-10D：生产环境升级与数据链路验收报告

> **报告声明**：本文全部数据、日志、哈希与测试结果均来自生产服务器 `117.72.83.67` 的真实执行与实时采集（未伪造或模拟任何数据，敏感凭据已脱敏）。
> - 项目基线：`main` @ `6a34a992aeba5f15fc8bcf6f578566dbbfaaff4c`（PR #76 已合并）。
> - 升级时间：`2026-12-25 21:53:59`～`21:54:48 CST`（`13:53:59Z`～`13:54:48Z`）。
> - 链路验证：`2026-12-25 21:55:22 CST`；归档补采：`2026-12-25 22:11:59`～`22:12:00 CST`；终态只读审计：`2026-12-25 22:12:27`～`22:12:34 CST`；一轮审核补证（纯只读）：`2026-12-25 22:31`～`22:33 CST`；二轮审核脚本复核（纯只读）：`2026-12-25 22:57 CST`。
> - 本阶段（含两轮审核补证）仅完成升级、验收、`2026-12-24`/`2026-12-25` 历史收盘归档修补与 10E 方案制定；**未重复写入归档、未删除任何生产备份、未覆盖任何 `v1` 原始归档、未修改生产调度配置、未启动全市场历史回补**。

---

## 一、生产升级结果（P0-1）

| 项目 | 实际结果 |
| --- | --- |
| 升级前运行版本 | `6661e09290fa324439f67e9766be290dd929df17`（Schema `v23`） |
| 升级后运行版本 | **`6a34a992aeba5f15fc8bcf6f578566dbbfaaff4c`**（含 PR #76 全部修复，Schema `v23`） |
| 升级脚本 | `deploy/scripts/update-production-from-git.sh /root/code/ai-quant-research main 23` |
| 升级前已验证备份 | `backup-20261225T135409Z-37a9bd21`（已通过恢复校验，保留） |
| 升级后已验证备份 | `backup-20261225T135440Z-d41279bc`（已通过恢复校验，保留） |
| 既有回滚备份 | `backup-20261225T075119Z-4c5f61e9`、`backup-20261225T075156Z-45e48022` 等全部保留（共 **14** 份 / **5** 份已验证，**0** 删除） |
| 健康检查 `GET /health` | `{"status":"ok","version":"0.2.0"}`（HTTP `200`） |
| 登录页 `GET /login` | HTTP `200`（已启用 `AI_QUANT_WEB_USERNAME` / `AI_QUANT_WEB_PASSWORD` / `AI_QUANT_WEB_SESSION_SECRET` 鉴权） |
| Nginx 状态 | `active` |
| 核心业务路由（未登录态） | `/`、`/market/heat`、`/market/heat/quality`、`/market/heat/relay`、`/market/heat/breadth`、`/market/heat/cycle` 均返回 HTTP `303` 并跳转至 `/login?next=<path>`（鉴权保护正常） |
| 核心业务路由（登录后态） | **待验证（本轮未执行）**：本环境未提供生产 Web 登录凭据；受只读与安全边界约束，未读取 `/etc/ai-quant/ai-quant.env` 口令、未伪造 Session Cookie、未向生产库写入 `login_succeeded` 审计记录。详见第 7.4 节人工/带凭据复核步骤 |
| Systemd 服务与定时器 | `ai-quant-web.service`、`ai-quant-sync.timer`、`ai-quant-backup.timer`、`ai-quant-monitor.timer` 均为 `active` |
| 备份定时单元配置 | `ExecStart=/usr/bin/env /opt/ai-quant/app/.venv/bin/ai-quant ops backup`（无自动清理参数） |

---

## 二、数据同步与调度验证结果（P0-2）

### 2.1 修复项实盘验证与验收结论

| 验证项 | 实盘结果 | 离线测试结论 | 验收结论 |
| --- | --- | --- | --- |
| **股票列表不再导致 `incremental_sync` 误跳过** | 在 `2026-12-25` 已有 `security_master` 成功任务（`task-6d5107c9d8004`）、`task-0ead6f81ce894` 历史误标 `deduplicated_targets=["incremental_sync"]` 及 `task-c71302290c5f4` 部分失败（`financial_metric`）的情况下，线上 `has_succeeded_dataset_today("incremental_sync", 2026-12-25)` 实测返回 **`false`**。 | `tests/test_market_heat_10b.py` 已通过（`test_10c_fix_p0_1_strict_incremental_sync_dedup`） | **通过（拒绝误跳过已实盘验证）** |
| **完整成功后的 `incremental_sync` 生产去重** | 因 `2026-12-25` 晚间 `task-c71302290c5f4` 发生 `financial_metric` 2 只股票版本冲突（整体状态为 `failed`），生产库在升级 `6a34a99` 后**尚无“完整成功 `incremental_sync`”实盘样本**；仅 `security_master`、`market_vote`、`market_forum`、`gold_price` 在生产端返回 `true`，`market_heat` 因 `v1` 为 `partial` 返回 `false`。 | **离线测试已通过**：`tests/test_market_heat_10b.py` 中 `test_10c_fix_r1_p0_1_dedup_over_100_single_stock_syncs`、`test_round1_p1_1_cross_source_dedup_and_force_semantics`、`test_p1_1_schedule_disjoint_partial_failed_dedup_and_benchmark` | **待验证（待下一交易日出现完整成功样本后实盘核验）** |
| **沪深 300 基准及时性核查** | `check_benchmark_timeliness(2026-12-25)` 返回：`symbol="csi000300"`、`latest_trade_date="2026-12-25"`、`lag_trading_days=0`、`timely=true`；`check_benchmark_timeliness(2026-12-24)` 同样返回 `lag_trading_days=0`、`timely=true`。上交所交易日历已连续覆盖至 `2026-12-31`（`session_no=8797`）。DuckDB 实表键值为 `published_benchmark_daily_bar.benchmark_id = 'INDEX.csi000300'`。 | 已通过 | **通过** |
| **收盘价（`f2`）与换手率（`f8`）采集** | 生产机直连 `datacenter-web.eastmoney.com`（`RPT_LICO_FN_CPD`）首页 500 行实测：`total_reported=5590`、**`f2 > 0` 有效 `497/500`**（其余 3 只为停牌/空行情）、**`f8 >= 0` 有效 `499/500`**、`max_f124_cst="2026-12-25T15:34:57+08:00"`。样本：`000001` `f2=12.06` / `f8=0.41%`、`000002` `f2=2.53` / `f8=3.88%`、`000006` `f2=4.69` / `f8=1.13%`。 | 已通过 | **通过（下一交易日收盘自动归档待持续观察）** |

### 2.2 `financial_metric` 版本冲突单独登记（严禁绕过保护机制）

从 `catalog.duckdb` 的 `financial_sync_partition`、`financial_report` 与 `security_master` 只读核查，当前持续触发每日失败的**仅 2 只活跃冲突股票**（另 2 只为历史遗留且 `2026-11-03` 后未再复发）：

| 证券代码 / 名称 | 状态 | 累计失败次数 / 起止时间 | 最新失败分区（`2026-12-25`） | 冲突参考报告与 `published_at` | 最新 `batch_id` 与错误摘要 |
| --- | --- | --- | --- | --- | --- |
| **`SSE.601318`**（中国平安） | **活跃冲突** | `42` 次（`2026-10-29 18:35:59`～`2026-12-25 18:36:36`） | `financial_metric:SSE.601318:2026-01-01:2026-12-25` | `financial-report-44ca1466f4bae504eb8b8358`（`2026-09-30` `q3`，`published_at=2026-10-29 00:00:00`，`observed_at=2026-10-28 10:35:07`） | `financial-metric-20261225T103628Z-e8e29684`；`raw_sha256=1923723be41fed4a5f93774452ea1d5d8cd30dbb32aa02a59f5bcfea79798dc7`；`changed facts require a separately verified publication time; historical version retained` |
| **`SSE.600022`**（山东钢铁） | **活跃冲突** | `41` 次（`2026-10-30 18:36:31`～`2026-12-25 18:36:29`） | `financial_metric:SSE.600022:2025-08-26:2025-12-31` | `financial-report-ae01d10654b2b1a320343ed2`（`2025-09-30` `q3`，`published_at=2025-10-25 00:00:00`，`observed_at=2026-10-22 10:35:18`） | `financial-metric-20261225T103628Z-e8e29684`；`raw_sha256=4c25189068fac093952f1dae4abf93f23f5e5dc54755d23ce253f47d0df1f036`；`changed facts require a separately verified publication time; historical version retained` |
| `SZSE.300750`（历史） | 未再复发 | `8` 次（`2026-10-23`～`2026-11-03`） | — | `financial-report-fb829b1bf3bb6bd0d68a2caf` | `changed facts require a separately verified publication time; historical version retained` |
| `SZSE.002594`（历史） | 未再复发 | `2` 次（`2026-11-02`～`2026-11-03`） | — | `financial-report-32c26e1c02094a40788c870f` | `changed facts require a separately verified publication time; historical version retained` |

> **处置原则**：以上均属财务版本时间点（PIT）保护正常拦截，**严禁跳过校验或覆盖历史财务版本**；须人工核对对应财报的真实修正公告发布时间后，按新版本发布时间独立入库。`42 + 41 + 8 + 2 = 93` 条，与 `financial_sync_partition` 历史累计失败数完全一致。

### 2.3 `2026-12-25` 两套调度实际执行核查（未修改调度配置）

| 调度入口 | 执行时间（CST） | 任务 ID / 状态 | 实际结果 |
| --- | --- | --- | --- |
| 应用内 `daily_sync_schedule`（`16:00`） | `16:00:11`～`16:01:34` | `task-0ead6f81ce894` / `partial`（任务表 `failed`） | 升级前（`6661e09`）执行：`security_master`、`market_vote`、`market_forum`、`gold_price` 成功；`incremental_sync` 当时被误跳过；`market_heat` 因缺少 `f2` 为 `partial`。 |
| Systemd `ai-quant-sync.timer`（`18:30`） | `18:31:11`～`18:36:46` | `task-c71302290c5f4` / `failed`（`exit 1`，CPU `4m06.8s`） | 实际执行了 13 只受管股票与指数/公告/财务同步：将 `published_benchmark_daily_bar` 与 `published_daily_bar (qfq/none)` 均更新至 **`2026-12-25`**；唯一失败数据集为 `financial_metric`（上述 2 只活跃版本冲突保护）。 |

**观察**：升级到 `6a34a99` 后，下一交易日（`2026-12-28`）起两套调度将使用严格去重逻辑；若 `financial_metric` 两只版本冲突仍未人工处置，当日 `incremental_sync` 仍会诚实维持 `failed`/`partial`，届时须单独验证「日线/基准已成功但财务冲突」与「完整成功 `incremental_sync`」两种场景的去重行为。

### 2.4 行业分类免费数据源可用性检查（生产机实测）

| 数据源 | 生产机实测结果 | 结论 |
| --- | --- | --- |
| `push2.eastmoney.com`（现有 `board_listing("industry")` 主源） | `TemporaryFeedError` / `curl (56) Connection closed abruptly`（两次复测均断开） | **云机 IP 持续受阻**（同步影响 `push2his.eastmoney.com`） |
| `datacenter-web.eastmoney.com`（`RPT_LICO_FN_CPD` `f100`） | HTTP `200`，首页 500 行 **`f100` 非空 `499/500`（`99.8%`）** | **高可用**，可作为当前行业归属直接来源（与 `f2`/`f8` 同请求获取） |
| `vip.stock.finance.sina.com.cn/q/view/newSinaHy.php` | HTTP `200`（`6,439` 字节） | **可用**，可作为行业板块备用源 |

### 2.5 统一调度建议方案（暂未修改生产配置）

1. **核心行情与基准（`incremental_sync` + `security_master`）**：以应用内 `16:00` 调度作为每日主执行入口；将 `ai-quant-sync.timer` 调整为 **18:30 仅在当日 `incremental_sync` 未完全成功时补偿**（待下一交易日完整成功样本验证生产去重后评估是否精简重复 `timer`）。
2. **市场热度收盘归档（`market_heat`）**：维持 `16:00`（交易日 15:00 后）；升级 `6a34a99` 后 `center_stocks()` 已含 `f2`/`f8`，预计下一交易日（`2026-12-28`）起自动产出完整 `close_price` 归档。
3. **行业分类快照（`industry_snapshot`）**：当前不宜直接启用依赖 `push2.eastmoney.com` 的旧抓取路径；建议在后续小任务中补充 `datacenter-web.eastmoney.com`（`f100`）+ 新浪行业备用提取后，再勾选启用每日 `industry_snapshot` 并按生效日写入 `security_industry_history`（不伪造历史）。
4. **备份定时器**：保持 `ai-quant-backup.timer` 每日 `02:39` 仅创建一致性备份、不自动清理。

---

## 三、历史收盘归档修复前后对比（P0-3）

### 3.1 修复前预检与数据源交叉核验

1. **`push2his.eastmoney.com`**：生产机连接断开（`curl (56)`），不可用。
2. **`web.ifzq.gtimg.cn/appstock/app/newfqkline/get`**：初次 12 线程并发出现会话挂起与短时 TLS 超时（已安全终止进程并清理临时文件），**未写入任何半成品**。
3. **`quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData`（`scale=240` 未复权）**：
   - 预检覆盖沪 / 深 / 北交所（含 `bj920000` 两日数据齐全），单线程 keep-alive 拉取全部 **`5,577`** 只证券耗时 **`322.64s`**、**错误 `0` 条**。
   - **独立真值交叉核验 ①（本地 DuckDB `published_daily_bar none`）**：13 只受管股票 × 2 个交易日 = **`26 / 26` 完全一致，`max_abs_diff=0.000000`**（可复核离线命令见第 7.2 节）。
   - **独立真值交叉核验 ②（腾讯批量 `qt.gtimg.cn`，`80` 只/批、`3.14s`、错误 `0` 条）**：`2026-12-25` 全市场 **`5,576 / 5,576` 完全一致，`0` 偏差**，并补充当日真实 `turnover`（`%`）。一轮审核实盘抽样复核（第 7.3 节）再次确认 `000001`/`000002`/`600519`/`920000` 四只跨市场样本（含北交所）收盘价、昨收价与换手率逐位吻合。
4. **执行方式**：以 `ai-quant` 用户调用 `HeatStore.repair_archive(day, snapshot_override=supplement, allow_network_missing=False)` 原子发布独立 `v2.parquet`，权限保持 `0600 ai-quant:ai-quant`。

### 3.2 修复前后完整性对比与完整哈希

| 维度 | `2026-12-24` 修复前 (`v1`) | `2026-12-24` 修复后 (`v2`) | `2026-12-25` 修复前 (`v1`) | `2026-12-25` 修复后 (`v2`) |
| --- | --- | --- | --- | --- |
| 实际路径 | `/var/lib/ai-quant/data/cache/market-archive-v1/close/2026-12-24/v1.parquet` | `/var/lib/ai-quant/data/cache/market-archive-v1/close/2026-12-24/v2.parquet` | `/var/lib/ai-quant/data/cache/market-archive-v1/close/2026-12-25/v1.parquet` | `/var/lib/ai-quant/data/cache/market-archive-v1/close/2026-12-25/v2.parquet` |
| 大小 / 权限 / 属主 | `262,331 B` / `0600` / `ai-quant:ai-quant` | `286,746 B` / `0600` / `ai-quant:ai-quant` | `262,985 B` / `0600` / `ai-quant:ai-quant` | `305,448 B` / `0600` / `ai-quant:ai-quant` |
| **完整 SHA256** | `13f9c079a7d3ed8f1ac3eaf67169b8d5cb5e03049d1a9f66de944869d1358861` | **`88faa2bb2718e1c647f1052d98c64c9b77063eb953976fb96c1a64290eb2bf43`** | `de0a0a91c8f2143046bb3dae0d40464535e1654829dd4b9757bb0a02be663671` | **`aa87b9aa25dc7eac9db73800c0af2606319cd26111aa35ed9c2f990b50b75fe5`** |
| `supersedes` | `null` | **`v1`** | `null` | **`v1`** |
| 归档状态 | `partial` | **`complete`** | `partial` | **`complete`** |
| 股票数 (`in_universe`) | `5,572` | `5,572` | `5,576` | `5,576` |
| `price > 0` 有效数 | **`0`** | **`5,572`（`100%`）** | **`0`** | **`5,576`（`100%`）** |
| `turnover >= 0` 有效数 | `0` | **`0`（未补齐，见遗留问题 #4）** | `0` | **`5,576`（`100%`）** |
| `required_missing_codes` | `["close_price"]` | **`[]`** | `["close_price"]` | **`[]`** |
| `missing_codes` | `["close_price","reason_text"]` | `["reason_text"]`（可选） | `["close_price","reason_text"]` | `["reason_text"]`（可选） |
| `conflict_count` | `0` | `0` | `0` | `0` |
| `market_time` | `2026-12-24T16:04:10+08:00` | **`2026-12-24T16:04:10+08:00`（原样保留）** | `2026-12-25T16:00:42+08:00` | **`2026-12-25T16:00:42+08:00`（原样保留）** |
| `fetched_at` | `2026-12-24T16:04:35+08:00` | `2026-12-25T22:11:59+08:00` | `2026-12-25T16:00:58+08:00` | `2026-12-25T22:11:59+08:00` |
| `available_at` | `2026-12-24T16:04:35+08:00` | `2026-12-25T22:11:59+08:00` | `2026-12-25T16:00:58+08:00` | `2026-12-25T22:11:59+08:00` |
| `published_at` | `2026-12-24T16:04:36+08:00` | `2026-12-25T22:11:59+08:00` | `2026-12-25T16:01:01+08:00` | `2026-12-25T22:11:59+08:00` |
| `archive.source` / 行级 `source` 列 | `沪深300取自腾讯行情，A 股行情取自东方财富数据中心` | **保留原基础文案**（注：补采来源记于 `archive.warnings`） | `沪深300取自腾讯行情，A 股行情取自东方财富数据中心` | **保留原基础文案**（注：补采来源记于 `archive.warnings`） |
| 补采来源记录（`archive.warnings` 原文） | 无 | `"历史补采收盘价：新浪历史日线(quotes.sina.cn scale=240, 未复权none)（2026-12-25T22:11:59+08:00），覆盖 5572/5572 只；换手率无可靠历史批量源保持缺失"` | 无 | `"历史补采收盘价：新浪历史日线(scale=240 未复权none) + 腾讯批量行情(qt.gtimg.cn 换手率与交叉校验)（2026-12-25T22:11:59+08:00），覆盖 5576/5576 只"` |

---

## 四、最新全市场数据完整性统计（P0-4）

采集时间：`2026-12-25 22:12:27`～`22:12:34 CST`（一轮审核复核 `22:33 CST` 数值一致）。

| 检查项目 | 真实生产结果 | 口径与说明 |
| --- | --- | --- |
| **全市场股票** | **`5,593`** | `security_master`：active `5,593` / suspended `0` / delisted `0` |
| **历史日线（252 日窗口）** | **`13 / 5,593`（`0.23%`）** | 窗口 `2025-12-12`～`2026-12-25`（可用 `252` 日，`18:31` 更新后已满 252 日）。`qfq` 与 `none` 各 `40,988` 行（`13` 只受管股票，`2012-01-04`～`2026-12-25`），未覆盖 `5,580` 只、缺 `1,406,160` 条 |
| **MA20、MA60** | MA20: **`6/13` (`46.2%`)** · 覆盖 **`0.2%`**<br>MA60: **`6/13` (`46.2%`)** · 覆盖 **`0.2%`** | `2026-12-25`（母集 `5,593`），状态均为 **`样本不足`** |
| **252 日新高、60 日新低** | 252 日新高: **`2/13` (`15.4%`)** · 覆盖 **`0.2%`**<br>60 日新低: **`2/13` (`15.4%`)** · 覆盖 **`0.2%`** | `2026-12-25`（`252` 日窗口已就绪，从 `unavailable` 解锁为 **`样本不足`**） |
| **行业分类** | 已覆盖 **`0`** / 缺失 **`5,593`** | `security_master.industry` 全空；`security_industry_history` `0` 行（详见 2.4 节） |
| **沪深 300** | 最新 **`2026-12-25`** · 滞后 **`0` 天** | `published_benchmark_daily_bar`（`benchmark_id='INDEX.csi000300'`）共 `3,638` 行（`2012-01-04`～`2026-12-25`），`timely=true`；当日基准涨跌幅 `-0.68%` |
| **收盘归档（近 30 个上交所交易日，`2026-11-16`～`2026-12-25`）** | **完整 `2`** / 可修复 `0` / 不可修复 `4` / 缺失 `24` | `cache/market-archive-v1/close`：`2026-12-24`、`2026-12-25` 为 **`complete` (`v2`)**；`cache/market-heat-v1` 中另有 `2026-12-16`、`12-21`、`12-22`、`12-23` 共 4 份旧版 **`legacy-v1`**（`partial_unrecoverable`）；其余 `24` 日缺失。合计 `2+0+4+24=30` |
| **情绪周期（`cycle-v1`，`market-sentiment-v1`）** | 有效 **`5`** 日 · 当前 **`观察中`** | 得分：`12-21` `80.48`、`12-22` `42.85`、`12-23` `50.66`、`12-24` `62.62`、`12-25` `35.66`。未确认原因：`连续有效交易日不足 6 日（当前窗口 5/6）`。预计 `12-28` 可计算 `H`/`D`，最早可能确认日为 `12-29` |
| **服务器资源** | CPU `2 vCPU` · RAM `1.92 GiB`（已用 `544.9 MiB` / 可用 `1.39 GiB`） · Swap `2.00 GiB`（已用 `420.0 MiB` / 可用 `1.59 GiB`） · 磁盘 `39.0 GiB`（已用 `18.9 GiB` / 剩余 `18.1 GiB`，**`52%`**） | `ai-quant-web.service` 当前 `134.2 MiB` / 峰值 `156.5 MiB`；`catalog.duckdb` `285M`、`cache/` `444M`、`backups/` `3.72 GiB`（14 份 / 5 份已验证）、`artifacts/` `97.5 MiB` |

---

## 五、当前遗留问题

1. **`push2.eastmoney.com` / `push2his.eastmoney.com` 云机 IP 受阻**：影响原有东财 `board_listing("industry")` 行业快照与 AkShare 东财历史 K 线接口。**10E 回补前须优先验证/接入可用备用源**（实测 `quotes.sina.cn` `scale=240` 与 `datacenter-web.eastmoney.com` `f100` 均稳定可用；`web.ifzq.gtimg.cn` 高并发会触发短时限频）。
2. **`financial_metric` 两只活跃财务版本冲突（已单独登记，见 2.2 节）**：`SSE.601318`（中国平安，`42` 次）与 `SSE.600022`（山东钢铁，`41` 次），另含历史未复发 `SZSE.300750`（`8` 次）与 `SZSE.002594`（`2` 次），合计 `93` 条；严禁绕过保护机制。同时导致生产库尚无 `6a34a99` 之后的“完整成功 `incremental_sync`”样本（去重正向验证标记为**待验证**）。
3. **历史 `sync_partition` 遗留 `40` 条 `positive_prices` 失败**：均发生于 `2026-10-13`～`2026-12-04`，无新增。
4. **`2026-12-24` 归档换手率未补齐（遗留状态：`0 / 5,572`）**：因新浪历史批量日线 `quotes.sina.cn`（`scale=240`）不返回换手率字段，为避免伪造已如实留空（`turnover=None`）。虽不影响收盘价校验与 `archive.status="complete"`，但任何依赖 `2026-12-24` 换手率的分析需明确排除或等待后续可靠历史换手率源补采（并发布 `v3` 版本）。
5. **归档行级 `source` 列未拆分补采源**：`2026-12-24/v2.parquet` 与 `2026-12-25/v2.parquet` 行级 `source` 列均沿用基础归档来源文本，实际补采来源与时间目前记录于 Arrow 元数据 `archive.warnings`。
6. **备份占用上升至 `3.72 GiB`（14 份）**：每次升级产生约 `285M`×2 的备份，当前剩余磁盘 `18.1 GiB`；10E 全量回补前建议先按审核确认清理策略释放冗余空间。
7. **主要业务页面登录后验证未在本轮执行**：详见第 1 节与第 7.4 节说明。

---

## 六、10E 全市场历史数据回补执行方案（本阶段仅设计，未启动）

### 6.1 已有能力与待开发能力边界（对照 `6a34a99` 实际代码核查）

| 能力项 | 当前状态（`6a34a99`） | 代码位置 / 说明 |
| --- | --- | --- |
| 显式计划确认与断点续传 | **已有能力** | `HeatBackfillStore`（`src/ai_quant_assistant/storage/heat_backfill.py`），持久化至 `market-archive-v1/backfill_state.json`，含 `InterProcessFileLock` 跨进程锁 |
| 单批执行 / 后台连续执行 / 暂停与重启恢复 | **已有能力** | `run_next_batch(max_batches=1..10)`、`start_background()`、`pause()`（`.backfill.pause`）、`recover_interrupted()` |
| 队列分离、分类跳过与单股有界重试 | **已有能力** | `pending` / `failed` / `skipped` / `exhausted` 四队列隔离；单股上限 `max_symbol_retries=3`；批内异常退避 `backoff_base_seconds * 2**attempt`（上限 `10.0s`）；批间停顿 `pause_seconds`（默认 `0.25s`） |
| 覆盖率实盘对账 | **已有能力** | `reconcile_covered()` 与 `inspect_backfill_coverage()` 联动，区分 `queue_done` 与 `all_covered` |
| 基础磁盘预算校验 | **已有能力（基础版）** | `check_backfill_disk_budget()`（`src/ai_quant_assistant/storage/operations.py:554`）：默认 **`min_free_mb=1024.0`（`1 GiB`）** + 动态公式 `estimated_new + (db + estimated_new) + headroom`，**非 `5 GiB` 硬阈值** |
| **单批失败率 `> 30%` 或连续 `2` 批全失败自动熔断** | **待开发（10E 全量前必修）** | 当前后台循环无失败率百分比熔断器，仅在 `status in ("complete","paused","failed")` 时停止 |
| **磁盘剩余 `< 5 GiB` 或使用率 `> 85%` 自动暂停** | **待开发（10E 全量前必修）** | 需将 `min_free_mb` 硬底线提高至 `5120 MB`（`5 GiB`），并增加磁盘使用率 `> 85%` 批间拦截 |
| **可用物理内存 `< 250 MiB` 自动暂停** | **待开发（10E 全量前必修）** | 当前无运行时内存水位采集与拦截 |
| **Swap 使用率 `> 70%` 自动暂停** | **待开发（10E 全量前必修）** | 当前无 Swap 水位采集与拦截 |
| **单批内逐股请求限速（`0.3–0.8s`）** | **待开发（10E 全量前必修）** | 当前 `pause_seconds` 仅作用于批间，不含单股请求间隔节流 |
| **备用历史日线源（`quotes.sina.cn` / 腾讯限速源）** | **待开发（视东财实测决定）** | 当前 `build_market_sync_executor()` 仍走现有 AkShare/东财链路；接入前须确保复权口径可追溯、禁止混源不标注 |

### 6.2 目标与首批强制单批执行策略

- **目标范围**：全市场 `5,593` 只股票（剔除已有 `13` 只覆盖，待补 `5,580` 只）× 最近 `252` 个交易日（`qfq` + `none` 双复权，约 `2.81M` 条 `published_daily_bar` 行）。
- **首批 `50` 只强制单批执行模式**：在完成上述待开发保护机制之前（及首批试跑阶段），**首批 `50` 只必须使用单批执行模式（`run_next_batch(max_batches=1)`，页面点击「执行下一批」），严禁直接启动 `start_background()` 后台连续回补**。
- **数据源策略**：因生产机实测 `push2his.eastmoney.com` 受阻，首批 `50` 只先实测现有 AkShare/东财同步成功率；若东财持续断开，则在独立 PR 中为回补执行器接入 **`quotes.sina.cn` / 腾讯限速备用**（保持复权可追溯，禁止混源不标注）。
- **全量回补准入条件**：上述第 6.1 节中 **5 项待开发保护与限速项全部开发完成并通过自动化测试与验收**后，才允许开启多批/后台连续全量回补。

### 6.3 2 GB 内存环境资源评估

- **当前余量**：物理内存可用 `1.39 GiB`、Swap 可用 `1.59 GiB`、Web 服务稳态 `134.2 MiB`。
- **单批（50 只 × 252 日）预算**：新增进程峰值预计 `250–500 MiB`，DuckDB 批写入暂存 `< 100 MiB`，安全运行余量充足（**严禁多批并发**，并与 `16:00` / `18:30` / `02:39` 调度窗口错开执行）。
- **磁盘预算**：全量 `2.81M` 行预计使 `catalog.duckdb` 从 `285M` 增至约 `0.6–1.1 GiB`（需以首批 `50` 只实测校准）；若保留 `10` 份全量备份，备份目录将增至约 `6–11 GiB`，**启动全量前须先执行经确认的备份保留方案并确保剩余磁盘 ≥ `8 GiB`**。

### 6.4 计划停止条件与恢复方案（自动拦截项须按 6.1 节开发后生效）

| 触发条件 | 实现阶段 | 动作 | 恢复方案 |
| --- | --- | --- | --- |
| 根分区剩余磁盘 `< 5 GiB` 或使用率 `> 85%` | **待开发（10E 前）** | **自动暂停**，禁止启动下一批 | 核查 `cache/` 与备份目录，经确认清理冗余备份或扩容磁盘后从断点续跑 |
| 可用物理内存 `< 250 MiB` 或 Swap 使用率 `> 70%` | **待开发（10E 前）** | **自动暂停**下一批，等待内存释放 | 检查是否有并发同步/备份任务重叠，确认释放后再以更小批次（如 `25` 只）继续 |
| 单批接口失败率 `> 30%` 或连续 `2` 批全失败 | **待开发（10E 前）** | **自动熔断停止**，保留失败明细 | 排查上游封禁/限频并切换备用源，人工确认后用 `retry_only` 重试失败股票 |
| 出现 DuckDB 锁冲突或进程异常退出 | **已有（锁 + 恢复）** | 保留已提交批次与断点 | 确认无残留锁进程，重启前校验 `catalog.duckdb` 可读性，必要时用回滚备份恢复 |
| 任何批次出现复权/价格单位异常 | **人工巡检 + 待补校验** | 立即终止并隔离异常批次 | 保留旧数据版本，修复数据源映射后重新执行受影响证券 |

---

## 七、实际执行的命令、可复核脚本与验证证据（脱敏）

### 7.1 升级、服务状态与归档修补摘要命令

```bash
# 1. 升级生产至 main (6a34a99, Schema v23)
export PATH="/root/.local/bin:/root/.cargo/bin:/usr/local/bin:$PATH"
git -C /root/code/ai-quant-research fetch origin main
git -C /root/code/ai-quant-research checkout main
git -C /root/code/ai-quant-research merge --ff-only origin/main
bash /opt/ai-quant/app/deploy/scripts/update-production-from-git.sh /root/code/ai-quant-research main 23
# 输出: release_commit=6a34a992aeba5f15fc8bcf6f578566dbbfaaff4c schema_version=23
#       pre_upgrade_backup_id=backup-20261225T135409Z-37a9bd21
#       post_upgrade_backup_id=backup-20261225T135440Z-d41279bc

# 2. 服务、定时器与未登录 HTTP 校验
curl -sS -w " [%{http_code}]\n" http://127.0.0.1:8080/health
# 输出: {"status":"ok","version":"0.2.0"} [200]
systemctl is-active nginx ai-quant-web.service ai-quant-sync.timer ai-quant-backup.timer ai-quant-monitor.timer
# 输出: 全部 active

# 3. 归档修补（已于 2026-12-25 22:11:59 执行完成，本轮未重复写入）
#    - 以 ai-quant 用户调用 HeatStore.repair_archive(day, snapshot_override=supplement, allow_network_missing=False)
#    - 数据源: quotes.sina.cn (scale=240 未复权 none) + qt.gtimg.cn (2026-12-25 换手率与交叉校验)
#    - 产出: close/2026-12-24/v2.parquet & close/2026-12-25/v2.parquet (0600 ai-quant:ai-quant)
```

### 7.2 可复核只读脚本：归档哈希 + 严格集合/差异交叉校验 + `inspect_backfill_coverage()` 复核

```python
# 在生产机执行: /opt/ai-quant/app/.venv/bin/python - <<'PY'（纯只读，无写入、无联网）
from collections import Counter
import hashlib, json
from pathlib import Path
import duckdb, pyarrow.parquet as pq
from ai_quant_assistant.research.heat_breadth import inspect_backfill_coverage

archive_close = Path("/var/lib/ai-quant/data/cache/market-archive-v1/close")
con = duckdb.connect("/var/lib/ai-quant/data/catalog.duckdb", read_only=True)

for day in ("2026-12-24", "2026-12-25"):
    for ver in ("v1.parquet", "v2.parquet"):
        p = archive_close / day / ver
        sha = hashlib.sha256(p.read_bytes()).hexdigest()
        pf = pq.ParquetFile(p)
        meta = json.loads(pf.schema_arrow.metadata[b"archive"].decode("utf-8"))
        print(day, ver, p.stat().st_size, sha, meta["status"], meta["supersedes"], meta["required_missing_codes"])

    tbl = pq.read_table(
        archive_close / day / "v2.parquet",
        columns=["code", "price", "turnover", "change", "in_universe"],
    )
    arch_rows = tbl.to_pylist()
    arch_counts = Counter(str(r["code"]) for r in arch_rows)
    arch_dup_codes = sorted(c for c, n in arch_counts.items() if n > 1)
    arch_map = {str(r["code"]): r for r in arch_rows}

    db_rows = con.execute(
        """SELECT sm.symbol, pdb.close
           FROM published_daily_bar pdb
           JOIN security_master sm ON sm.security_id = pdb.security_id
           WHERE pdb.trade_date = CAST(? AS DATE) AND pdb.adjustment = 'none'
           ORDER BY sm.symbol""",
        [day],
    ).fetchall()
    db_counts = Counter(str(s) for s, _ in db_rows)
    db_dup_codes = sorted(c for c, n in db_counts.items() if n > 1)
    db_map = {str(s): (float(c) if c is not None else None) for s, c in db_rows}

    expected_set = set(db_map.keys())
    actual_unique_set = set(arch_map.keys())
    matched, missing, mismatched = [], [], []
    max_diff = 0.0
    for sym in sorted(expected_set):
        db_close = db_map[sym]
        arch_rec = arch_map.get(sym)
        arch_price = float(arch_rec["price"]) if (arch_rec is not None and arch_rec["price"] is not None) else None
        if sym not in actual_unique_set or arch_price is None or db_close is None:
            missing.append((sym, arch_price, db_close))
            continue
        diff = abs(arch_price - db_close)
        max_diff = max(max_diff, diff)
        if diff <= 1e-4:
            matched.append(sym)
        else:
            mismatched.append((sym, arch_price, db_close, round(diff, 6)))

    print(
        f"CROSSCHECK {day}: "
        f"expected_unique={len(expected_set)}, "
        f"actual_unique_archive={len(actual_unique_set)}, "
        f"matched={len(matched)}/{len(expected_set)}, "
        f"missing={len(missing)}, "
        f"db_dup={len(db_dup_codes)}, "
        f"archive_dup={len(arch_dup_codes)}, "
        f"price_mismatch={len(mismatched)}, "
        f"max_abs_diff={max_diff:.6f}"
    )
    if missing:
        print("  MISSING:", missing)
    if db_dup_codes or arch_dup_codes:
        print("  DUPLICATES:", {"db": db_dup_codes, "archive": arch_dup_codes})
    if mismatched:
        print("  MISMATCHED:", mismatched)
    for sym in ("000001", "000002", "600519", "920000"):
        r = arch_map.get(sym)
        if r is not None:
            print(f"  SAMPLE {sym}: price={r['price']} turnover={r['turnover']} change={r['change']} in_universe={r['in_universe']}")

cov = inspect_backfill_coverage(con, target_days=252, end_date="2026-12-25")
print(
    "COVERAGE_252D:",
    json.dumps(
        {
            k: cov[k]
            for k in (
                "window_start",
                "window_end",
                "eval_start",
                "eval_end",
                "security_count",
                "covered_security_count",
                "uncovered_security_count",
                "available_days",
                "earliest_date",
                "latest_date",
                "total_missing_bars",
            )
        },
        ensure_ascii=False,
    ),
)
print("csi300:", con.execute("SELECT benchmark_id, COUNT(*), MIN(trade_date), MAX(trade_date) FROM published_benchmark_daily_bar GROUP BY benchmark_id").fetchall())
con.close()
PY
```

**二轮审核实盘只读复核输出（`2026-12-25 22:57 CST`）**：
```text
2026-12-24 v1.parquet 262331 13f9c079a7d3ed8f1ac3eaf67169b8d5cb5e03049d1a9f66de944869d1358861 partial None ['close_price']
2026-12-24 v2.parquet 286746 88faa2bb2718e1c647f1052d98c64c9b77063eb953976fb96c1a64290eb2bf43 complete v1 []
CROSSCHECK 2026-12-24: expected_unique=13, actual_unique_archive=5572, matched=13/13, missing=0, db_dup=0, archive_dup=0, price_mismatch=0, max_abs_diff=0.000000
  SAMPLE 000001: price=12.06 turnover=None change=-0.33 in_universe=True
  SAMPLE 000002: price=2.72 turnover=None change=-2.86 in_universe=True
  SAMPLE 600519: price=1526.75 turnover=None change=-0.59 in_universe=True
  SAMPLE 920000: price=9.23 turnover=None change=0.54 in_universe=True
2026-12-25 v1.parquet 262985 de0a0a91c8f2143046bb3dae0d40464535e1654829dd4b9757bb0a02be663671 partial None ['close_price']
2026-12-25 v2.parquet 305448 aa87b9aa25dc7eac9db73800c0af2606319cd26111aa35ed9c2f990b50b75fe5 complete v1 []
CROSSCHECK 2026-12-25: expected_unique=13, actual_unique_archive=5576, matched=13/13, missing=0, db_dup=0, archive_dup=0, price_mismatch=0, max_abs_diff=0.000000
  SAMPLE 000001: price=12.06 turnover=0.41 change=0.0 in_universe=True
  SAMPLE 000002: price=2.53 turnover=3.88 change=-6.99 in_universe=True
  SAMPLE 600519: price=1531.49 turnover=0.17 change=0.31 in_universe=True
  SAMPLE 920000: price=8.99 turnover=0.53 change=-2.6 in_universe=True
COVERAGE_252D: {"window_start": "2025-12-12", "window_end": "2026-12-25", "eval_start": "2025-12-12", "eval_end": "2026-12-25", "security_count": 5593, "covered_security_count": 13, "uncovered_security_count": 5580, "available_days": 252, "earliest_date": "2025-12-12", "latest_date": "2026-12-25", "total_missing_bars": 1406160}
csi300: [('INDEX.csi000300', 3638, datetime.date(2012, 1, 4), datetime.date(2026, 12, 25))]
```

### 7.3 可复核抽样交叉验证：腾讯行情接口 `qt.gtimg.cn`（`2026-12-25`）

```bash
curl -sS "https://qt.gtimg.cn/q=sz000001,sz000002,sh600519,bj920000" | iconv -f GBK -t UTF-8
```

**实盘输出（`2026-12-25 22:33 CST`，与第 7.2 节 `2026-12-24` 及 `2026-12-25` `v2.parquet` 逐项一致）**：
```text
code=000001 name=平安银行 close=12.06 prev_close=12.06 dt=20261225161500 pct=0.00 turnover=0.41
code=000002 name=万  科Ａ close=2.53 prev_close=2.72 dt=20261225161436 pct=-6.99 turnover=3.88
code=600519 name=贵州茅台 close=1531.49 prev_close=1526.75 dt=20261225161444 pct=0.31 turnover=0.17
code=920000 name=安徽凤凰 close=8.99 prev_close=9.23 dt=20261225153238 pct=-2.60 turnover=0.53
```

### 7.4 页面验证记录与登录后人工复核命令

**本轮已执行（未登录态 HTTP 检查，无凭据读取）**：
```text
GET /health               -> HTTP 200 | {"status":"ok","version":"0.2.0"}
GET /login                -> HTTP 200
GET /                     -> HTTP 303 | Location=/login?next=/
GET /market/heat          -> HTTP 303 | Location=/login?next=/market/heat
GET /market/heat/quality  -> HTTP 303 | Location=/login?next=/market/heat/quality
GET /market/heat/relay    -> HTTP 303 | Location=/login?next=/market/heat/relay
GET /market/heat/breadth  -> HTTP 303 | Location=/login?next=/market/heat/breadth
GET /market/heat/cycle    -> HTTP 303 | Location=/login?next=/market/heat/cycle
```

**登录后验证（待执行，由持凭据用户人工/脚本复核，不泄露密码）**：
```bash
# 在本地或安全会话中通过 stdin / 环境变量提供凭据，勿将密码写入命令行历史
COOKIE_JAR="$(mktemp)"
curl -sS -c "$COOKIE_JAR" -X POST \
  -d "username=$AI_QUANT_WEB_USERNAME" \
  -d "password=$AI_QUANT_WEB_PASSWORD" \
  -o /dev/null -w "login=%{http_code}\n" \
  "http://127.0.0.1:8080/login"
for path in / /market/heat /market/heat/quality /market/heat/relay /market/heat/breadth /market/heat/cycle; do
  curl -sS -b "$COOKIE_JAR" -o /dev/null -w "$path=%{http_code}\n" "http://127.0.0.1:8080$path"
done
curl -sS -b "$COOKIE_JAR" -X POST -o /dev/null "http://127.0.0.1:8080/logout"
rm -f "$COOKIE_JAR"
```
> 验收核对点：登录态下 `/market/heat`（选 `2026-12-25`）显示完整归档、`2026-12-24`/`2026-12-25` 数据质量为 `完整`、市场广度为 `样本不足`（覆盖 `0.2%`）、情绪周期为 `观察中`（`5/6`）。
