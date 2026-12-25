# MARKET-HEAT-10D：生产环境升级与数据链路验收报告

> **报告声明**：本文全部数据、日志、哈希与测试结果均来自生产服务器 `117.72.83.67` 的真实执行与实时采集（未伪造或模拟任何数据，敏感凭据已脱敏）。
> - 项目基线：`main` @ `6a34a992aeba5f15fc8bcf6f578566dbbfaaff4c`（PR #76 已合并）。
> - 升级时间：`2026-12-25 21:53:59`～`21:54:48 CST`（`13:53:59Z`～`13:54:48Z`）。
> - 链路验证：`2026-12-25 21:55:22 CST`；归档补采：`2026-12-25 22:11:59`～`22:12:00 CST`；终态只读审计：`2026-12-25 22:12:27`～`22:12:34 CST`。
> - 本阶段仅完成升级、验收、`2026-12-24`/`2026-12-25` 历史收盘归档修补与 10E 方案制定；**未删除任何生产备份、未覆盖任何 `v1` 原始归档、未修改生产调度配置、未启动全市场历史回补**。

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
| Nginx 状态 | `active` |
| 核心业务路由（未登录态） | `/`、`/market/heat`、`/market/heat/quality`、`/market/heat/relay`、`/market/heat/breadth`、`/market/heat/cycle` 均返回 HTTP `303`（鉴权跳转正常） |
| Systemd 服务与定时器 | `ai-quant-web.service`、`ai-quant-sync.timer`、`ai-quant-backup.timer`、`ai-quant-monitor.timer` 均为 `active` |
| 备份定时单元配置 | `ExecStart=/usr/bin/env /opt/ai-quant/app/.venv/bin/ai-quant ops backup`（无自动清理参数） |

---

## 二、数据同步与调度验证结果（P0-2）

### 2.1 修复项实盘验证

| 验证项 | 实盘结果 | 结论 |
| --- | --- | --- |
| **股票列表不再导致 `incremental_sync` 误跳过** | 在 `2026-12-25` 已有 `security_master` 成功任务（`task-6d5107c9d8004`）、`task-0ead6f81ce894` 历史误标 `deduplicated_targets=["incremental_sync"]` 及 `task-c71302290c5f4` 部分失败（`financial_metric`）的情况下，线上 `has_succeeded_dataset_today("incremental_sync", 2026-12-25)` 实测返回 **`false`**。 | **通过** |
| **真正成功任务正确去重** | 当日真实完成的 `security_master`、`market_vote`、`market_forum`、`gold_price` 均返回 **`true`**；`market_heat` 因 `v1` 状态为 `partial` 返回 **`false`**；`incremental_sync` 因 `financial_metric` 失败返回 **`false`**。 | **通过** |
| **沪深 300 基准及时性核查** | `check_benchmark_timeliness(2026-12-25)` 返回：`symbol="csi000300"`、`latest_trade_date="2026-12-25"`、`lag_trading_days=0`、`timely=true`（`沪深300基准已同步至 2026-12-25。`）；`check_benchmark_timeliness(2026-12-24)` 同样返回 `lag_trading_days=0`、`timely=true`。上交所交易日历已连续覆盖至 `2026-12-31`（`session_no=8797`）。 | **通过** |
| **收盘价（`f2`）与换手率（`f8`）采集** | 生产机直连 `datacenter-web.eastmoney.com`（`RPT_LICO_FN_CPD`）首页 500 行实测：`total_reported=5590`、**`f2 > 0` 有效 `497/500`**（其余 3 只为停牌/空行情）、**`f8 >= 0` 有效 `499/500`**、`max_f124_cst="2026-12-25T15:34:57+08:00"`。样本：`000001` `f2=12.06` / `f8=0.41%`、`000002` `f2=2.53` / `f8=3.88%`、`000006` `f2=4.69` / `f8=1.13%`。 | **通过** |

### 2.2 `2026-12-25` 两套调度实际执行核查（未修改调度配置）

| 调度入口 | 执行时间（CST） | 任务 ID / 状态 | 实际结果 |
| --- | --- | --- | --- |
| 应用内 `daily_sync_schedule`（`16:00`） | `16:00:11`～`16:01:34` | `task-0ead6f81ce894` / `partial`（任务表 `failed`） | 升级前（`6661e09`）执行：`security_master`、`market_vote`、`market_forum`、`gold_price` 成功；`incremental_sync` 当时被误跳过；`market_heat` 因缺少 `f2` 为 `partial`。 |
| Systemd `ai-quant-sync.timer`（`18:30`） | `18:31:11`～`18:36:46` | `task-c71302290c5f4` / `failed`（`exit 1`，CPU `4m06.8s`） | 实际执行了 13 只受管股票与指数/公告/财务同步：将 `published_benchmark_daily_bar` 与 `published_daily_bar (qfq/none)` 均更新至 **`2026-12-25`**；唯一失败数据集为 `financial_metric`（2 只财务报告版本冲突保护：`SSE.600022` 等历史遗留）。 |

**观察**：在 `18:31` 运行前，`ai-quant-sync.service` 本应在应用内 `16:00` 完成 `incremental_sync` 后自动去重；因为当日 `16:00` 尚在旧版 `6661e09` 且发生了误去重，故 `18:31` 执行了补跑并成功更新了 `2026-12-25` 行情与沪深 300 基准。升级到 `6a34a99` 后，下一交易日（`2026-12-28`）起两套调度将使用严格去重逻辑。

### 2.3 行业分类免费数据源可用性检查（生产机实测）

| 数据源 | 生产机实测结果 | 结论 |
| --- | --- | --- |
| `push2.eastmoney.com`（现有 `board_listing("industry")` 主源） | `TemporaryFeedError` / `curl (56) Connection closed abruptly`（两次复测均断开） | **云机 IP 持续受阻**（同步影响 `push2his.eastmoney.com`） |
| `datacenter-web.eastmoney.com`（`RPT_LICO_FN_CPD` `f100`） | HTTP `200`，首页 500 行 **`f100` 非空 `499/500`（`99.8%`）** | **高可用**，可作为当前行业归属直接来源（与 `f2`/`f8` 同请求获取） |
| `vip.stock.finance.sina.com.cn/q/view/newSinaHy.php` | HTTP `200`（`6,439` 字节） | **可用**，可作为行业板块备用源 |

### 2.4 统一调度建议方案（暂未修改生产配置）

1. **核心行情与基准（`incremental_sync` + `security_master`）**：以应用内 `16:00` 调度作为每日主执行入口；将 `ai-quant-sync.timer` 调整为 **18:30 仅在当日 `incremental_sync` 未完全成功时补偿**（已由 `6a34a99` 的严格去重自动覆盖；如希望日志更干净，可评估在 `10E` 确认稳定后关闭重复 `timer` 或将其改为补偿任务）。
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
   - **独立真值交叉核验 ①（本地 DuckDB `published_daily_bar none`）**：13 只受管股票 × 2 个交易日 = **`26 / 26` 完全一致，`0` 偏差**。
   - **独立真值交叉核验 ②（腾讯批量 `qt.gtimg.cn`，`80` 只/批、`3.14s`、错误 `0` 条）**：`2026-12-25` 全市场 **`5,576 / 5,576` 完全一致，`0` 偏差**，并补充当日真实 `turnover`（`%`）。
4. **执行方式**：以 `ai-quant` 用户调用 `HeatStore.repair_archive(day, snapshot_override=supplement, allow_network_missing=False)` 原子发布独立 `v2.parquet`，权限保持 `0600 ai-quant:ai-quant`。

### 3.2 修复前后完整性对比

| 维度 | `2026-12-24` 修复前 (`v1`) | `2026-12-24` 修复后 (`v2`) | `2026-12-25` 修复前 (`v1`) | `2026-12-25` 修复后 (`v2`) |
| --- | --- | --- | --- | --- |
| 文件与大小 | `v1.parquet` (`262,331 B`) | `v2.parquet` (`286,746 B`) | `v1.parquet` (`262,985 B`) | `v2.parquet` (`305,448 B`) |
| 原始 `v1` SHA256 | `13f9c079…1358861` | **未变动（完全一致）** | `de0a0a91…e663671` | **未变动（完全一致）** |
| `supersedes` | `null` | **`v1`** | `null` | **`v1`** |
| 归档状态 | `partial` | **`complete`** | `partial` | **`complete`** |
| 股票数 (`in_universe`) | `5,572` | `5,572` | `5,576` | `5,576` |
| `price > 0` 有效数 | **`0`** | **`5,572`（`100%`）** | **`0`** | **`5,576`（`100%`）** |
| `turnover` 有效数 | `0` | `0`（历史批量源无换手率，诚实留空） | `0` | **`5,576`（`100%`）** |
| `required_missing_codes` | `["close_price"]` | **`[]`** | `["close_price"]` | **`[]`** |
| `missing_codes` | `["close_price","reason_text"]` | `["reason_text"]`（可选） | `["close_price","reason_text"]` | `["reason_text"]`（可选） |
| `conflict_count` | `0` | `0` | `0` | `0` |
| `market_time` | `2026-12-24T16:04:10+08:00` | **`2026-12-24T16:04:10+08:00`（原样保留）** | `2026-12-25T16:00:42+08:00` | **`2026-12-25T16:00:42+08:00`（原样保留）** |
| `fetched_at` | `2026-12-24T16:04:35+08:00` | `2026-12-25T22:11:59+08:00` | `2026-12-25T16:00:58+08:00` | `2026-12-25T22:11:59+08:00` |
| `available_at` | `2026-12-24T16:04:35+08:00` | `2026-12-25T22:11:59+08:00` | `2026-12-25T16:00:58+08:00` | `2026-12-25T22:11:59+08:00` |
| `published_at` | `2026-12-24T16:04:36+08:00` | `2026-12-25T22:11:59+08:00` | `2026-12-25T16:01:01+08:00` | `2026-12-25T22:11:59+08:00` |

> 完整 SHA256：
> - `2026-12-24/v1.parquet`：`13f9c079a7d3ed8f1ac3eaf67169b8d5cb5e03049d1a9f66de944869d1358861`（修复前后一致）
> - `2026-12-25/v1.parquet`：`de0a0a91c8f2143046bb3dae0d40464535e1654829dd4b9757bb0a02be663671`（修复前后一致）

---

## 四、最新全市场数据完整性统计（P0-4）

采集时间：`2026-12-25 22:12:27`～`22:12:34 CST`（`2026-12-25T14:12:34+00:00`）。

| 检查项目 | 真实生产结果 | 口径与说明 |
| --- | --- | --- |
| **全市场股票** | **`5,593`** | `security_master`：active `5,593` / suspended `0` / delisted `0` |
| **历史日线（252 日窗口）** | **`13 / 5,593`（`0.23%`）** | 窗口 `2025-12-12`～`2026-12-25`（可用 `252` 日，`18:31` 更新后已满 252 日）。`qfq` 与 `none` 各 `40,988` 行（`13` 只受管股票），未覆盖 `5,580` 只、缺 `1,406,160` 条 |
| **MA20、MA60** | MA20: **`6/13` (`46.2%`)** · 覆盖 **`0.2%`**<br>MA60: **`6/13` (`46.2%`)** · 覆盖 **`0.2%`** | `2026-12-25`（母集 `5,593`），状态均为 **`样本不足`** |
| **252 日新高、60 日新低** | 252 日新高: **`2/13` (`15.4%`)** · 覆盖 **`0.2%`**<br>60 日新低: **`2/13` (`15.4%`)** · 覆盖 **`0.2%`** | `2026-12-25`（`252` 日窗口已就绪，从 `unavailable` 解锁为 **`样本不足`**） |
| **行业分类** | 已覆盖 **`0`** / 缺失 **`5,593`** | `security_master.industry` 全空；`security_industry_history` `0` 行（详见 2.3 节） |
| **沪深 300** | 最新 **`2026-12-25`** · 滞后 **`0` 天** | `csi000300` 共 `3,638` 行（`2012-01-04`～`2026-12-25`），`timely=true`；当日基准涨跌幅 `-0.68%` |
| **收盘归档（近 30 个上交所交易日，`2026-11-16`～`2026-12-25`）** | **完整 `2`** / 可修复 `0` / 不可修复 `4` / 缺失 `24` | `2026-12-24`、`2026-12-25` 已修复为 **`complete` (`v2`)**；`2026-12-16`、`12-21`、`12-22`、`12-23` 为 `partial_unrecoverable`（`legacy-v1`）；其余 `24` 日缺失。合计 `2+0+4+24=30` |
| **情绪周期（`cycle-v1`，`market-sentiment-v1`）** | 有效 **`5`** 日 · 当前 **`观察中`** | 得分：`12-21` `80.48`、`12-22` `42.85`、`12-23` `50.66`、`12-24` `62.62`、`12-25` `35.66`。未确认原因：`连续有效交易日不足 6 日（当前窗口 5/6）`。预计 `12-28` 可计算 `H`/`D`，最早可能确认日为 `12-29` |
| **服务器资源** | CPU `2 vCPU` · RAM `1.92 GiB`（已用 `544.9 MiB` / 可用 `1.39 GiB`） · Swap `2.00 GiB`（已用 `420.0 MiB` / 可用 `1.59 GiB`） · 磁盘 `39.0 GiB`（已用 `18.9 GiB` / 剩余 `18.1 GiB`，**`52%`**） | `ai-quant-web.service` 当前 `134.2 MiB` / 峰值 `156.5 MiB`；`catalog.duckdb` `285M`、`cache/` `444M`、`backups/` `3.72 GiB`（14 份 / 5 份已验证）、`artifacts/` `97.5 MiB` |

---

## 五、当前遗留问题

1. **`push2.eastmoney.com` / `push2his.eastmoney.com` 云机 IP 受阻**：影响原有东财 `board_listing("industry")` 行业快照与 AkShare 东财历史 K 线接口。**10E 回补前须优先验证/接入可用备用源**（实测 `quotes.sina.cn` `scale=240` 与 `datacenter-web.eastmoney.com` `f100` 均稳定可用；`web.ifzq.gtimg.cn` 高并发会触发短时限频）。
2. **`financial_metric` 两只财务版本冲突**：`financial_sync_partition` 累计 `93` 条历史失败（每日新增 2 条：`SSE.600022` 等），属财务版本保护拦截，不可绕过，须单独核查修正公告发布时间后处理。
3. **历史 `sync_partition` 遗留 `40` 条 `positive_prices` 失败**：均发生于 `2026-10-13`～`2026-12-04`，无新增。
4. **`2026-12-24` 归档换手率留空**：因新浪历史 K 线不提供历史换手率，为避免伪造已如实留空（`turnover_non_null=0`），不影响归档 `complete` 状态与收盘价使用。
5. **备份占用上升至 `3.72 GiB`（14 份）**：每次升级产生约 `285M`×2 的备份，当前剩余磁盘 `18.1 GiB`；10E 全量回补前建议先按审核确认清理策略释放冗余空间。

---

## 六、10E 全市场历史数据回补执行方案（本阶段仅设计，未启动）

### 6.1 目标与首批策略

- **目标范围**：全市场 `5,593` 只股票（剔除已有 `13` 只覆盖，待补 `5,580` 只）× 最近 `252` 个交易日（`qfq` + `none` 双复权，约 `2.81M` 条 `published_daily_bar` 行）。
- **首批验证**：严格先执行 **1 批 `50` 只股票**（复用现有 `HeatBackfillStore` 与日线同步执行器，需在 `/market/heat/breadth` 确认计划后启动），不得直接启动全量。
- **数据源策略**：因生产机实测 `push2his.eastmoney.com` 受阻，10E 启动前先以 `50` 只实测现有 AkShare/东财同步成功率；若东财持续断开，则在独立 PR 中为回补执行器接入 **`quotes.sina.cn` / 腾讯限速备用**（保持复权可追溯，禁止混源不标注）。

### 6.2 限速、断点续传与失败重试

- **串行执行 + 限速**：单批内严格串行（并发 `1`），单股间隔 `0.3–0.8s`，批间退避 `5–15s`（遇超时/429/连接重置指数退避 `2s → 4s → 8s`，避免重演 `12` 线程触发限频）。
- **断点续传**：复用 `market-archive-v1/backfill_state.json`，每完成一批立即原子落盘，与 `16:00` / `18:30` / `02:39` 调度窗口错开执行。
- **重试上限与分类**：单股累计失败上限 `3` 次（超过转入 `exhausted`，不无限重试）；明确区分新股历史不足、停牌、无数据与接口失败，仅重试可恢复失败项。

### 6.3 2 GB 内存环境资源评估

- **当前余量**：物理内存可用 `1.39 GiB`、Swap 可用 `1.59 GiB`、Web 服务稳态 `134.2 MiB`。
- **单批（50 只 × 252 日）预算**：新增进程峰值预计 `250–500 MiB`，DuckDB 批写入暂存 `< 100 MiB`，安全运行余量充足（**严禁多批并发**）。
- **磁盘预算**：全量 `2.81M` 行预计使 `catalog.duckdb` 从 `285M` 增至约 `0.6–1.1 GiB`（需以首批 `50` 只实测校准）；若保留 `10` 份全量备份，备份目录将增至约 `6–11 GiB`，**启动全量前须先执行经确认的备份保留方案并确保剩余磁盘 ≥ `8 GiB`**。

### 6.4 停止条件与恢复方案

| 触发条件 | 动作 | 恢复方案 |
| --- | --- | --- |
| 根分区剩余磁盘 `< 5 GiB` 或使用率 `> 85%` | **立即自动暂停**，禁止启动下一批 | 先核查 `cache/` 与备份目录，经确认清理冗余备份或扩容磁盘后从断点续跑 |
| 可用物理内存 `< 250 MiB` 或 Swap 使用率 `> 70%` | 停止下一批，等待进程释放内存 | 检查是否有并发同步/备份任务重叠，确认释放后再以更小批次（如 `25` 只）继续 |
| 单批接口失败率 `> 30%` 或连续 `2` 批全失败 | 立即熔断停止，保留失败明细 | 排查上游封禁/限频并切换备用源，人工确认后用 `retry_only` 重试失败股票 |
| 出现 DuckDB 锁冲突或进程异常退出 | 保留当前已提交批次与断点 | 确认无残留锁进程，重启前校验 `catalog.duckdb` 可读性，必要时用回滚备份恢复 |
| 任何批次出现复权/价格单位异常 | 立即终止并隔离异常批次 | 保留旧数据版本，修复数据源映射后重新执行受影响证券 |

---

## 七、实际执行的命令与验证证据（脱敏）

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

# 2. 服务与健康检查
curl -sS -w " [%{http_code}]\n" http://127.0.0.1:8080/health
# 输出: {"status":"ok","version":"0.2.0"} [200]
systemctl is-active nginx ai-quant-web.service ai-quant-sync.timer ai-quant-backup.timer ai-quant-monitor.timer
# 输出: 全部 active

# 3. 链路验证 (dedup / CSI 300 / center_stocks f2&f8 / 行业源探测)
#    以只读脚本执行，验证结果见第二节：
#    - has_succeeded_dataset_today("incremental_sync", 2026-12-25) == False
#    - check_benchmark_timeliness(2026-12-25) == {symbol: "csi000300", lag_trading_days: 0, timely: True}
#    - datacenter-web f2 > 0: 497/500, f8 >= 0: 499/500, f100 非空: 499/500

# 4. 历史收盘归档修补 (ai-quant 用户执行 HeatStore.repair_archive, 保留 v1)
#    - 数据源: quotes.sina.cn (scale=240 未复权none) + qt.gtimg.cn (2026-12-25 换手率与交叉校验)
#    - 交叉校验: 本地 DuckDB 26/26 一致, 腾讯 2026-12-25 5,576/5,576 一致, 0 错误
#    - 结果: 2026-12-24/v2.parquet & 2026-12-25/v2.parquet 均为 complete, v1 SHA256 完全未变

# 5. 修复后全量只读审计
#    - 归档近 30 日: complete=2, partial_repairable=0, partial_unrecoverable=4, missing=24
#    - 252 日覆盖: 13/5,593 (0.23%), 沪深 300 最新 2026-12-25 (滞后 0 日)
#    - 情绪周期: market-sentiment-v1 有效 5/6 日 (观察中)
```
