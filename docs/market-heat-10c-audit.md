# MARKET-HEAT-10C：生产环境只读审计与部署准备报告（修订版）

> **审计声明**：本报告全部指标均来自生产服务器 `117.72.83.67` 的只读实时采集（无任何写库、部署、删备份、改调度或回补操作）。采集时间：
> - 主机与服务状态：`2026-12-25T08:01:36Z`（`2026-12-25 16:01:36 CST`）初采，`2026-12-25T08:06:01Z`（`2026-12-25 16:06:01 CST`）复核。
> - 数据库、归档、情绪周期与调度记录：`2026-12-25T08:04:45+00:00`（`2026-12-25 16:04:45 CST`）至 `16:05 CST`。
> - 东财数据中心 `f2` / `f8` 字段实测核验：`2026-12-25 16:15 CST`（见 1.6 节与 3.6 节）。
> - 说明：此前响应用户「更新下项目」指令，生产环境已于 `2026-12-25 15:51 CST` 通过 [`deploy/scripts/update-production-from-git.sh`](../deploy/scripts/update-production-from-git.sh) 升级至 `main`（`6661e09`），Schema 保持 `v23`。本阶段严格保持只读，不删除备份、不修改生产调度、不部署生产、不启动全市场回补。
> - 本修订版修正了 PR #75 初稿中的 6 项说明（部署路径、健康检查地址、备份保护机制、行情容量估算、旧版归档分类、情绪周期确认条件），并补充 `2026-12-24` / `2026-12-25` 收盘归档修复方案（暂不实际写入）。

---

## 一、生产环境审计

### 1.1 版本与主线差异

| 项目 | 实际值 | 核查结论 |
| --- | --- | --- |
| `origin/main` 最新提交 | `6661e09290fa324439f67e9766be290dd929df17` | PR #74 (`feat/market-heat-10b`) 已合并，主线 CI [#51620076627](https://github.com/buuuuuuuuu/ai-quant-research/actions/runs/51620076627) 通过 |
| 生产运行目录 `/opt/ai-quant/app` | `6661e09290fa324439f67e9766be290dd929df17` | 与 `main` **差异为 0**，工作区干净 |
| 生产镜像仓库 `/root/code/ai-quant-research` | `6661e09290fa324439f67e9766be290dd929df17` | 与 `main` **差异为 0** |
| 数据库 Schema 版本 | `v23` | 与 10B 要求一致，无新增迁移 |
| 应用健康检查（`GET /health`） | `{"status":"ok","version":"0.2.0"}` | 服务正常（路由位于 [`src/ai_quant_assistant/api/app.py`](../src/ai_quant_assistant/api/app.py#L668)，`ai-quant-web.service` 于 `15:51:45 CST` 启动） |
| 升级前 / 升级后已验证备份 | `backup-20261225T075119Z-4c5f61e9` / `backup-20261225T075156Z-45e48022` | 均已记录 `backup_verified` |
| 备份定时单元 | `/etc/systemd/system/ai-quant-backup.service` | 已切换为 `ai-quant ops backup`（移除 `--apply-retention`） |

### 1.2 计算与存储资源

采集时间：`2026-12-25 16:06:01 CST`（CPU 型号与负载采自 `16:01:36 CST`）。

| 资源项 | 总量 | 已用 | 可用 / 剩余 | 使用率 / 备注 |
| --- | --- | --- | --- | --- |
| CPU | `2 vCPU` | — | — | `Intel(R) Xeon(R) Gold 6148 CPU @ 2.40GHz`，运行 `132 天 5:06`，负载 `0.52, 0.25, 0.17`（采样时 `16:00` 任务刚完成） |
| 物理内存（RAM） | `1.92 GiB` (`2,059,096,064 B`) | `620.8 MiB` (`650,993,664 B`) | `1.31 GiB` (`1,408,102,400 B`) | `free=334.2 MiB`，`buff/cache=1.17 GiB` |
| 交换空间（Swap） | `2.00 GiB` (`2,147,479,552 B`) | `420.0 MiB` (`440,373,248 B`) | `1.59 GiB` (`1,707,106,304 B`) | 内存压力较低 |
| Web 服务进程内存 | — | 当前 `231.1 MiB` (`242,376,704 B`) | — | 启动后峰值 `409.1 MiB` (`428,949,504 B`) |
| 根分区磁盘 `/dev/vda3` | `39.0 GiB` (`41,849,925,632 B`) | `18.3 GiB` (`19,686,248,448 B`) | `18.6 GiB` (`20,016,480,256 B`) | **`50%`** |

### 1.3 数据、缓存与备份目录占用

| 目录 / 文件 | 占用 | 明细说明 |
| --- | --- | --- |
| `/var/lib/ai-quant/data` | `780.3 MiB` 表观 (`818,234,044 B`) / `921M` 块占用 | 含数据库与缓存目录 |
| └ `catalog.duckdb` | `279M` | 无残留 WAL 文件；包含全量业务表（`security_master`、`national_team_observation` `43,194`、`dq_result` `83,800`、`published_daily_bar` `81,950`、`adjustment_ratio` `40,975`、`financial_metric` `7,363`、`document_chunk` `725` 等） |
| └ `cache/` | `439M` | 主要子目录见下表 |
| `/var/lib/ai-quant/backups` | `3.16 GiB` (`3,396,485,120 B`) | 共 **12** 个 `.duckdb` 备份文件 |
| `/var/lib/ai-quant/artifacts` | `97.5 MiB` (`102,202,267 B`) | 报告与产物目录 |

`cache/` 主要子目录明细（`16:01:36 CST`）：

- `managed-stock`: `394M`
- `report_announcements`: `28M`
- `market-heat-v1`: `5.2M`（共 6 个交易日 parquet：`2026-12-16`、`2026-12-21`～`2026-12-25`）
- `daily_bars`: `5.1M`
- `financial_indicators`: `4.3M`
- `security-master-refresh`: `1012K`
- `benchmark_prices`: `732K`
- `market-archive-v1`: `540K`（`close/2026-12-24/v1.parquet` `257K`、`close/2026-12-25/v1.parquet` `257K`）
- `trading_calendar`: `280K`
- `market-attention-v1`: `264K`
- `investor-sources-v1`: `108K`
- `market-sentiment-v1`: `52K`
- `sge-au9999-daily.json`: `52K`
- `market-opinion-v1`: `40K`
- `stock_prices`: `40K`
- `market-opinion-live-v1`: `16K`

### 1.4 每日定时任务与重复执行核查

当前线上存在 **两套调度入口**，所有 systemd timer 均为 `active`：

| 调度源 | 触发时间（CST） | 最近一次运行 | 下次计划运行 | 当前状态 |
| --- | --- | --- | --- | --- |
| 应用内 `daily_sync_schedule` | 每日 `16:00`（`every_day`） | `2026-12-25 16:00:10` | `2026-12-26 16:00:00` | `partial`；已选 6 项：`incremental_sync`, `market_heat`, `market_vote`, `market_forum`, `gold_price`, `security_master`（**`industry_snapshot` 未启用**） |
| `ai-quant-sync.timer` | 每日约 `18:30` | `2026-12-24 18:34:32`（`18:39:32` 退出失败 `status=1`） | `2026-12-25 18:31:04` | `active` |
| `ai-quant-backup.timer` | 每日约 `02:39` | `2026-12-25 02:39:13`（成功） | `2026-12-26 02:39:32` | `active`（已改为仅备份、不自动清理） |
| `ai-quant-monitor.timer` | 每 15 分钟 | `2026-12-25 16:02:39` | `2026-12-25 16:17:39` | `active` |

**重复执行实证（近 5 个交易日 `operation_task` 统计）**：

- `2026-12-21`：`16:00` 应用调度跑完后，systemd `18:30` 再次执行（`standalone_or_stock` 当日共 26 成功 + 2 失败，对应 13 只受管股票 **重复跑 2 轮**）。
- `2026-12-22`：同上（26 成功 + 2 失败，**重复 2 轮**）。
- `2026-12-23`：同上（26 成功 + 2 失败，**重复 2 轮**）。
- `2026-12-24`：`12:26` 手动触发 + `16:00` 应用调度 + `18:34` systemd 独立任务（36 成功 + 3 失败，**共执行 3 轮**）。
- `2026-12-25`：10B 上线后首次 `16:00` 调度触发了去重逻辑，但**发生了误去重**（见 1.6 节问题 A）。今晚 `18:31:04` 的 `ai-quant-sync.timer` 尚未运行。

### 1.5 最近三次数据同步结果与失败原因

| 序 | 任务 ID | 开始～结束（CST） | 触发源 | 状态 | 结果与失败原因 |
| --- | --- | --- | --- | --- | --- |
| 1 | `task-0ead6f81ce894681b3ad7db3ac831955` | `2026-12-25 16:00:11`～`16:01:34` | 应用定时 (`schedule`) | `partial`（任务表 `failed`） | 5/6 成功、1/6 部分完成：`security_master`、`market_vote`、`market_forum`、`gold_price` 成功；`incremental_sync` 被误标记 `deduplicated=true` 跳过；`market_heat` 为 `partial`（`个股收盘价缺失或无效（5576 只）、涨停原因文本（暂无可靠源）`）。 |
| 2 | `ai-quant-sync.service`（独立进程） | `2026-12-24 18:34:32`～`18:39:32` | systemd (`ai-quant-sync.timer`) | `exit 1 / FAILURE` | `failed_datasets: ["financial_metric"]`。原因为两只股票的财务报告版本冲突保护拦截（历史版本已保留）：`SSE.601318`（`financial-report-44ca1466f4bae504eb8b8358`）与 `SSE.600022`（`financial-report-ae01d10654b2b1a320343ed2`），`financial_sync_partition` 累计 `91` 条历史失败记录。 |
| 3 | `task-bb2b925542fa46ed81d2ad0dd76958a1` | `2026-12-24 16:00:10`～`16:05:09` | 应用定时 (`schedule`) | `partial`（任务表 `failed`） | 升级前（旧版本）执行：4/6 完全成功、2/6 部分完成（`incremental_sync` 与 `market_heat` 同时出现在 `partial_targets` 与 `failed_targets`，该重复问题已在 10B 修复）。原因为 `financial_metric` 失败及收盘归档 `close_price` 缺失（`5572` 只）。 |

另注：`sync_partition` 历史遗留 **`40` 条** `failed` 记录，全部为 `daily_bar` 的 `blocking data-quality failure: positive_prices`，时间跨度为 `2026-10-13 18:30:54` 至 `2026-12-04 18:34:38`（无新增）。

### 1.6 实证线上问题（已在 `MARKET-HEAT-10C-FIX` 分支修复，尚未部署生产）

1. **问题 A（P0-1）：`incremental_sync` 被前序 `security_master` 误去重跳过**
   - 根因：`daily_schedule.py` 与 `operations.py` 原去重查询仅判断 `status='succeeded'` 与 `scope='full'` 缺省，未严格校验 `dataset`、`as_of`、`scope=='full'`、`failed_datasets`、`stages` 与 `deduplicated_targets`。
   - 修复：在 [`src/ai_quant_assistant/storage/operations.py`](../src/ai_quant_assistant/storage/operations.py) 中提取统一校验函数 `is_succeeded_full_incremental_sync()`，同时为 `IncrementalSyncService` 结果写入 `"dataset": "incremental_sync"`；应用调度与 systemd 独立同步双路径共同复用并**移除 `LIMIT 100`**（按 `as_of`、目标数据集与非 `partial` 范围过滤），彻底排除 `security_master`、单股同步、部分成功、其他数据集与仅被跳过的记录，且 100+ 单股任务追加后仍能命中前序全量成功记录。
2. **问题 B（P1-1）：`benchmark_timeliness` 符号不匹配 & 未限定已发布行情与 `SSE` 日历**
   - 根因：原默认查询 `INDEX.csi000300`（生产 `benchmark_master.symbol` 为 `csi000300`），读取未过滤发布的 `benchmark_daily_bar`，且滞后天数 SQL 缺少 `AND exchange = 'SSE'`（三所合并会放大 3 倍）。
   - 修复：在 [`src/ai_quant_assistant/storage/daily_schedule.py`](../src/ai_quant_assistant/storage/daily_schedule.py) 中默认解析 `sync_benchmark_symbol`（`csi000300`），改查 `published_benchmark_daily_bar`，滞后天数严格限定 `exchange = 'SSE'`，兼容 `normalize_trading_calendar()` 仅生成开市日记录的实际格式——利用 `previous_open_date`、`next_open_date`、`session_no` 校验锚点与链条连续性，正常周末与节假日（`last_next > as_of` 或显式 `is_open = FALSE` 覆盖）可正常判断，而真正的中间缺失或末端覆盖不足仍返回 `lag_trading_days=None, timely=False`。
3. **问题 C（P0-2）：收盘归档 `close_price` 全量缺失**
   - 根因：[`src/ai_quant_assistant/providers/market_heat.py`](../src/ai_quant_assistant/providers/market_heat.py) 中 `center_stocks()` 的 `quoteColumns` 仅请求 `f3,f6,f124,f100,f14,f21`，缺少 `f2`（收盘价）与 `f8`（换手率）。
   - 真实返回核验（`2026-12-25 16:15 CST` 与腾讯 `qt.gtimg.cn` 交叉校验）：
     - `000001 平安银行`：东财数据中心 `f2=12.06` 元、`f3=0.0%`、`f8=0.41%`、`f124=2026-12-25T15:34:36+08:00`；腾讯 `price=12.06`、`pct=0.00`、`turnover=0.41`。
     - `000002 万  科Ａ`：东财数据中心 `f2=2.53` 元、`f3=-6.99%`、`f8=3.88%`；腾讯 `price=2.53`、`pct=-6.99`、`turnover=3.88`。
     - 首页 500 行边界样本：`000610 *ST西旅`、`000656 金科股份` 为 `f2='-'` / `f3='-'` / `f6='-'` / `f8=0.0`（停牌无成交）；`001235` 全字段 `None`。
   - 修复：`center_stocks()` 补充 `f2` 与 `f8`；`_valid_stocks()` 对 `f2 <= 0` 或 `f8 < 0` 或非数值统一降级为 `None`，严禁伪造价格。

---

## 二、数据完整性审计

采集时间：`2026-12-25 16:04:45 CST` ～ `16:05 CST`（情绪周期 `market-sentiment-v1` 实采时间 `2026-12-25 12:37 UTC`；窗口日历按 `trading_calendar WHERE exchange = 'SSE' AND is_open = TRUE` 过滤；注：`trading_calendar` 内含 `SSE`、`SZSE`、`BSE` 三所，每所各 `8,797` 个开市日）。

| 检查项目 | 真实生产结果 | 口径与说明 |
| --- | --- | --- |
| **全市场股票** | **`5,593`** | `security_master`：active `5,593` / suspended `0` / delisted `0`（注：`2026-12-25 16:00` 刷新批次写入 `5,585` 行，主表历史累计 `5,593` 行） |
| **历史日线（满足 252 个交易日）** | **`0 / 5,593`（`0.0%`）** | `inspect_backfill_coverage(target_days=252, today='2026-12-25')`：窗口 `2025-12-12`～`2026-12-25`（可用 `251` 个交易日，最新日 `2026-12-24`）。`published_daily_bar (qfq)` 仅覆盖 **`13`** 只受管股票（`40,975` 行），累计缺失 `1,406,173` 条 |
| **MA20、MA60 有效覆盖率** | MA20: **`0.2%`** (`4/13`)<br>MA60: **`0.2%`** (`6/13`) | 按最新有行情日 `2026-12-24` 计算（母集 `5,593` 只，仅 `13` 只覆盖）。两项状态均为 **`样本不足`** |
| **252 日新高、60 日新低有效覆盖率** | 252 日新高: **`0.0%`** (`0/0`, `rate=null`)<br>60 日新低: **`0.2%`** (`1/13`) | `2026-12-24`：252 日新高因窗口内仅 `251` 个有效日，状态 `unavailable` / `样本不足`；60 日新低覆盖 `13/5,593`，状态 `样本不足` |
| **行业分类** | 已覆盖 **`0`** / 缺失 **`5,593`** | `security_master.industry` 全为空；`security_industry_history` 为 `0` 行 / `0` 只证券（`industry_snapshot` 调度尚未启用） |
| **沪深 300** | 最新数据日期 **`2026-12-23`** | `benchmark_master.symbol = 'csi000300'`，共 `3,636` 行（`2012-01-04`～`2026-12-23`），落后于 `2026-12-24` / `2026-12-25` |
| **收盘归档（最近 30 个上交所交易日，`2026-11-16`～`2026-12-25`）** | 完整 **`0`** / 部分可修补 **`2`** / **部分不可修补 `4`** / 缺失 **`24`** | **修订说明**：按 [`heat_archive.py`](../src/ai_quant_assistant/storage/heat_archive.py#L665-L747) 同时传入 `heat_store=HeatStore(cache_dir)` 后口径：`2026-12-24`、`2026-12-25` 为 `partial_repairable`（有 `v1.parquet`，缺必填 `close_price` 与可选 `reason_text`）；`2026-12-16`、`2026-12-21`、`2026-12-22`、`2026-12-23` 为 **`partial_unrecoverable`（`legacy-v1`）**（仅旧版 `market-heat-v1/*.parquet` 存在，无逐股收盘归档）；其余 **`24`** 日两者均无，记为 `missing`。合计 `0+2+4+24=30`。 |
| **情绪周期（`cycle-v1`）** | 全部为 **`观察中`**（无法判定阶段） | **数据来源修订**：情绪周期必须使用 **`market-sentiment-v1` 的赚钱效应 `S` 分数**（而非 `market-heat-v1` 市场热度分）。生产 `market-sentiment-v1/` 仅存 5 个交易日：`2026-12-21` (`80.48`)、`2026-12-22` (`42.85`)、`2026-12-23` (`50.66`)、`2026-12-24` (`62.62`)、`2026-12-25` (`35.66`)（无 `2026-12-16`）。仅连续 `5/6` 个有效交易日，未满足预热窗口。**确认条件验算**：见下方说明。 |

> **情绪周期确认条件说明（`cycle-v1`，基于 `market-sentiment-v1` 赚钱效应 `S`）**：
> - 达到连续 `6/6` 个有效交易日（假设 `2026-12-28` 正常采集）仅意味着可开始计算温度 `H` 与动量 `D` 并评估候选阶段，**并不等于当日必然确认阶段**。
> - 按 [`heat_cycle.py`](../src/ai_quant_assistant/research/heat_cycle.py#L14-L27) 规则，仅 **`冰点`（`H ≤ 20`）** 与 **`高潮`（`H ≥ 80 且 D ≥ 0`）** 为**当日确认**；`退潮`、`修复`、`发酵`、`分歧` 均需**连续 2 个交易日命中同一候选**方可确认。
> - 以生产 `market-sentiment-v1` 现有 5 个 `S` 值验算：`H(2026-12-23) = (80.48 + 42.85 + 50.66) / 3 = 58.00`（未取整 `57.9967`），而 `H(2026-12-28) = (62.62 + 35.66 + S_1228) / 3 = 32.76 + S_1228 / 3`。在 `0 ≤ S_1228 ≤ 100` 约束下，`H(2026-12-28)` 的数学区间为 **`[32.76, 66.09]`**，`D(2026-12-28)` 的区间为 **`[-25.24, +8.10]`**，**不可能触发 `冰点`（`H ≤ 20`）或 `高潮`（`H ≥ 80`）**。
> - 因此 **`2026-12-28` 最多显示「候选 · 1/2」或继续「观察中」；最早可能出现已确认阶段的日期为 `2026-12-29`**（前提是 `12-28` 与 `12-29` 连续两日命中同一规则）。

> **历史回补断点状态**：`market-archive-v1/backfill_state.json` 不存在，尚未启动任何全市场历史回补任务。

---

## 三、执行方案（待确认后实施）

### 3.1 生产升级与回滚方案

- **当前状态**：生产已运行 `6661e09`（Schema `v23`）。
- **修复合入后的升级步骤**：
  1. 待本修复 PR 审核通过并合入 `main` 且 GitHub Actions 全绿后执行。
  2. 使用仓库实际脚本路径升级：
     ```bash
     PATH="/root/.local/bin:/root/.cargo/bin:/usr/local/bin:$PATH" \
       bash /opt/ai-quant/app/deploy/scripts/update-production-from-git.sh \
       /root/code/ai-quant-research main 23
     ```
     脚本会自动生成并校验升级前/升级后备份。
  3. 验证 **`GET /health`** 返回 `{"status":"ok","version":"0.2.0"}`、五个 `/market/heat*` 路由与全部 4 个 systemd unit。
- **回滚方案与恢复点**：
  - 本次 `v23 → v23` 无 Schema 变更，代码回退通常只需停止 `ai-quant-web.service`、切回上一提交并重启。
  - 若需同时恢复 `6661e09` 升级前数据库状态，回滚依赖已验证备份 **`backup-20261225T075119Z-4c5f61e9`**（`283.0 MB`，`2026-12-25 15:51 CST`）；**该备份已明确排除在 3.2 节实际清理计划之外**。升级后已验证恢复点为 `backup-20261225T075156Z-45e48022`（`283.0 MB`，`15:52 CST`）。

### 3.2 历史备份清理预案与实际保护机制

**本阶段仅预览，未删除任何文件。** 当前 `/var/lib/ai-quant/backups` 共 **12** 份（`3,396,485,120 B` ≈ `3.16 GiB`）。

**保护机制核实**（[`operations.py`](../src/ai_quant_assistant/storage/operations.py#L790-L960)）：
- `DatabaseBackupService.prune(dry_run=False, ...)` 强制要求 `confirm=True` 且 `preview_token` 与当前预览完全一致，并以 `strict=True` 查询 `operation_audit`（查询失败时 fail-closed，拒绝删除）。
- 实际保护集合为：**最新已验证备份**（`latest_verified_backup_id`）+ **最新一份备份**（`newest_id`）+ **最近 `7` 个日槽位与 `4` 个周槽位内各最新的一份**。
- **重要说明**：自动策略**仅保护最新一份已验证备份**，并不会自动保护所有历史已验证备份。因此虽然默认 GFS 预览会列出 **3** 份候选（`817.3 MiB`），但因 `backup-20261225T075119Z-4c5f61e9` 为 `6661e09` 升级前回滚依赖的唯一已验证备份，**在实际执行清理计划时将其明确排除保留（暂缓删除）**；待回滚观察期结束且确认新版本稳定后再重新评估。
- **修订后实际建议清理**：保留 **10** 份（含回滚恢复点 `4c5f61e9` 与最新已验证 `45e48022`），仅清理其余 **2** 份（`backup-20261224T053134Z-f5a9e448` + `backup-20261218T183441Z-bba2693d`），预计释放 **`560,226,304 B` ≈ `534.3 MiB`**。若使用自动化 `prune()` 执行，须先确保不误删回滚备份（或先对目标日槽位备份执行校验确认）。

| 备份 ID | 大小 | 创建时间（CST） | 校验状态 | 槽位（日 / 周） | 预案动作 | 原因说明 |
| --- | --- | --- | --- | --- | --- | --- |
| `backup-20261225T075156Z-45e48022` | `283.0 MB` | `2026-12-25 15:52` | 已校验 | `2026-12-25` / `2026-W52` | **保留（受保护）** | 最新已验证升级后备份 + 最新一份 |
| `backup-20261225T075119Z-4c5f61e9` | `283.0 MB` | `2026-12-25 15:51` | 已校验 | `2026-12-25` / `2026-W52` | **排除清理（回滚保留）** | GFS 自动预览标记候选，但为 3.1 节升级前回滚恢复点，实际清理明确排除 |
| `backup-20261224T183918Z-b8cfa447` | `283.0 MB` | `2026-12-25 02:39` | 未校验 | `2026-12-24` / `2026-W52` | 保留 | 日槽位 `2026-12-24` 最新一份 |
| `backup-20261224T053134Z-f5a9e448` | `275.0 MB` | `2026-12-24 13:31` | 已校验 | `2026-12-24` / `2026-W52` | **建议删除** | 同日已有更新备份，非当前升级回滚点 |
| `backup-20261223T183849Z-ed02b20e` | `279.8 MB` | `2026-12-24 02:38` | 未校验 | `2026-12-23` / `2026-W52` | 保留 | 日槽位 `2026-12-23` |
| `backup-20261222T183114Z-9310bf24` | `276.3 MB` | `2026-12-23 02:31` | 未校验 | `2026-12-22` / `2026-W52` | 保留 | 日槽位 `2026-12-22` |
| `backup-20261221T183855Z-e9e047f4` | `274.5 MB` | `2026-12-22 02:38` | 未校验 | `2026-12-21` / `2026-W52` | 保留 | 日槽位 `2026-12-21` |
| `backup-20261220T183515Z-f14a4a66` | `267.5 MB` | `2026-12-21 02:35` | 未校验 | `2026-12-20` / `2026-W51` | 保留 | 日槽位 `2026-12-20` & 周槽位 `W51` |
| `backup-20261219T183710Z-9ba6fe8b` | `259.8 MB` | `2026-12-20 02:37` | 未校验 | `2026-12-19` / `2026-W51` | 保留 | 日槽位 `2026-12-19` |
| `backup-20261218T183441Z-bba2693d` | `259.3 MB` | `2026-12-19 02:34` | 未校验 | `2026-12-18` / `2026-W51` | **建议删除** | 超出 7 日槽位且 `2026-W51` 已有更新备份 |
| `backup-20261213T183955Z-970c89ff` | `253.0 MB` | `2026-12-14 02:39` | 未校验 | `2026-12-13` / `2026-W50` | 保留 | 周槽位 `2026-W50` |
| `backup-20261206T183546Z-444fa4f0` | `245.0 MB` | `2026-12-07 02:35` | 未校验 | `2026-12-06` / `2026-W49` | 保留 | 周槽位 `2026-W49` |

### 3.3 首次 50 只股票小批量验证方案

1. **前置条件**：部署本修复分支并确认 `GET /health`、P0-1 去重、P0-2 `f2`/`f8` 采集与 P1-1 `csi000300` 核查正常；避开 `16:00` / `18:30` / `02:39` 定时窗口执行。
2. **计划确认**：在 `/market/heat/breadth` 页面预览并确认 `target_days=252`、`batch_size=50`、`mode=incremental` 计划。
3. **执行与观测**：仅运行 **1 批（50 只股票）**，实测记录单批耗时、Web 服务峰值内存、Swap 变化、`catalog.duckdb` 新增字节数、`cache/` 新增体积、失败股票分类与重试计数，用来**校准 3.4 节全量估算**。

### 3.4 全市场历史行情补齐预计耗时与资源消耗（按行量重估）

> 以下为**未经 50 只小批量实测校准的工程估算**。不再以整库 `279M`（含其他大表）做等比外推，改按实际新增行数与 DuckDB 列式存储特征估算。

- **规模**：[`DataSyncSpec`](../src/ai_quant_assistant/domain/models.py#L83-L84) 在请求 `qfq` 或 `hfq` 时会自动追加 `none`；因此 `5,593` 只股票 × `252` 个交易日 ≈ `1.41M` 条 `qfq` 行 + `1.41M` 条 `none` 行 ≈ **`2.82M` 条 `published_daily_bar` 行**（另有约 `1.41M` 条 `adjustment_ratio` 及配套 `dq_result` / `sync_partition` 记录）。
- **批次数**：按每批 `50` 只共 **`112` 批**。
- **预计耗时**（串行限速）：乐观 `2.5–3 小时`（`1.5s`/只），中性 `5–6 小时`（`3s`/只），保守 `9–12 小时`（`6s`/只含限频退避）。
- **预计磁盘增量（按单行估算）**：
  - `published_daily_bar`（`2.82M` 行 × `60–140 B/行` 压缩后列存区间）：约 **`170–395 MiB`**。
  - `adjustment_ratio`（`1.41M` 行）+ `dq_result` / `sync_partition` / `data_coverage` / 索引与 DuckDB 页碎片：约 **`100–280 MiB`**。
  - **DuckDB 预计总增量**：约 **`0.3–0.8 GiB`**（`catalog.duckdb` 从 `279M` 预计增至约 **`0.6–1.1 GiB`**）。
  - **缓存目录增量**：视 AkShare 原始缓存落盘策略而定，需在 50 只实测时测量 `cache/daily_bars` 与 `cache/managed-stock` 实际增速。
  - **备份目录叠加影响**：若保留 `9` 份全量备份，备份目录预计从 `3.16 GiB` 增至约 **`5.4–9.9 GiB`**。在当前 `18.6 GiB` 可用磁盘下仍可容纳，但余量收窄；若后续扩展至多年全历史（3–5 年），`9` 份全量备份将逼近或耗尽磁盘，因此**仍须在全量回补前确认备份清理与保留策略**。
- **预计内存**：每批 `50` 只 × `252` 日单批峰值预计 `300–650 MiB`，严禁多批并发。

### 3.5 免费数据源可用性及备用方案

采集时间：`2026-12-25 16:01:36 CST`（只读 `curl -I --max-time 6` 连通性探测）。

| 数据源端点 | HTTP 状态 | 响应耗时 | 说明与可用性判断 |
| --- | --- | --- | --- |
| `https://datacenter-web.eastmoney.com` | `200` | `0.149s` | 可达，东财数据中心主源（已实测验证 `f2`/`f8` 可用且与腾讯一致） |
| `https://push2.eastmoney.com` | `404` | `0.057s` | TCP/TLS 可达（根路径 `HEAD` 返回 404 属预期） |
| `https://qt.gtimg.cn` | `200` | `0.143s` | 可达，腾讯行情（沪深 300 实时备用源） |
| `https://gushitong.baidu.com` | `301` | `0.180s` | 可达，百度股市通投票源（当日 `0.94s` 成功） |
| `https://stock.xueqiu.com` | `403` | `0.064s` | 裸 `HEAD` 被 WAF 拦截，实际抓取需合法会话头 |
| `https://hq.sinajs.cn` | `403` | `5.116s` | 裸 `HEAD` 被拦截且较慢，仅作备用 |

### 3.6 `2026-12-24`、`2026-12-25` 历史收盘归档修复方案（暂不实际写入）

- **现状**：`market-archive-v1/close/2026-12-24/v1.parquet`（`5,572` 行）与 `2026-12-25/v1.parquet`（`5,576` 行）均已保留原始 `zt_pool` / `dt_pool` / `zb_pool` / `yesterday_zt` 等记录，`conflict_count=0`，但全量缺失必填字段 `close_price`（及可选 `reason_text`），状态为 `partial_repairable`。
- **实际修复入口与时间戳机制**：
  1. **修复入口**：调用 [`HeatStore.repair_archive(day, snapshot_override=supplement, allow_network_missing=False)`](../src/ai_quant_assistant/storage/market_heat.py#L510-L625)（底层由 `self.archive.save_close()` 发布独立 **`v2.parquet`**，严禁覆盖 `v1.parquet`，并保留 `supersedes="v1"` 追溯链）。
  2. **合并时间戳语义**（本轮已加固 `_merge_snapshots()` 与 `repair_archive()`）：
     - **`market_time`**：保留原始 `v1` 的行情时间（仅当原归档缺失时才取补采值）。
     - **`fetched_at` / `available_at`**：使用严格 ISO 校验（`_parse_valid_iso()`）与 `_later_iso()` 取补采与原归档中**较晚的真实有效时间**，并确保 `available_at >= fetched_at`。当 `snapshot_override` **缺少**或传入**非法** `fetched_at`/`available_at` 时，保守使用本次修复执行时间（记录告警），**严禁继承旧归档的可用时间**；回退合并更早本地快照时也不会将时间倒拨。
     - **`published_at`**：由 `HeatArchiveStore.save_close()` 按本次原子发布时刻写入。
  3. **严禁用当日实时行情回填历史日期**；必须按精确交易日（`2026-12-24` 或 `2026-12-25`）获取对应的历史未复权（`none`）日线收盘价（`close > 0`，单位：元）与当日换手率（`turnover >= 0`，单位：`%`）。
  4. **数据来源优先级**：
     - 优先使用现有免费历史日线源（如 AkShare / 东财历史 `none` 日线或经核验可比的腾讯历史日线），校验 `symbol`、`trade_date`、`close > 0` 与成交量/成交额一致性。
     - 停牌或当日无成交股票维持 `price=None` 并标注 `trade_status`，**禁止用前收盘价或均值填充**。
  5. **验收标准**：生成 `v2.parquet` 后重跑 `audit_archive_completeness(..., heat_store=HeatStore(cache_dir))`，检查 `close_price` 缺失股票仅限真实停牌/无成交股票，并记录未覆盖原因（`reason_text` 暂无可靠源维持可选缺失）。
  6. **当前状态**：本阶段**未执行实际写入**，等待修复部署与审核确认后按上述方案执行。

---

## 四、本阶段边界与待验收确认项

- 本次修复分支仅包含代码修复、回归测试与本文档修订，**未修改现有评分公式或情绪周期公式**，**未部署生产、未删除备份、未修改生产调度、未启动全市场回补、未写入 `2026-12-24`/`2026-12-25` 归档**。
- 待本 PR 审核通过并部署后，再逐项确认：
  1. 按 3.6 节执行 `2026-12-24`、`2026-12-25` 收盘归档 `v2` 修补。
  2. 按 3.2 节（或调整后的已校验优先策略）清理冗余备份。
  3. 统一 `16:00` 与 `18:30` 每日调度分工，并启用 `industry_snapshot`。
  4. 启动首次 `50` 只股票 × `252` 日小批量回补验证并校准 3.4 节估算。
