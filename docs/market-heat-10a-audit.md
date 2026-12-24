# MARKET-HEAT-10A 生产数据质量与运维专项排查报告

> 排查时间：2026-12-24（基于生产服务器 `117.72.83.67` 只读核查，主线基线 `e0e63142a89aec388af62c6727c76e370623c2e0`，Schema `v23`）。
> 本次排查**未修改生产配置、未删除生产备份、未执行全市场回补、未自动开启新增调度、未覆盖任何历史成功快照**。

---

## 1. P0-3：`2026-12-23` 昨日涨停收益差异追踪（`31 / +1.85%` vs `32 / +1.48%`）

### 原始证据链（`603360` · ST百傲）

| 日期 | `market-sentiment-v1` `up_meta['603360']` | `market-heat-v1` 个股行情 | `zb` / `down_codes` |
|---|---|---|---|
| `2026-12-21` | `{'lbc': 2, 'fbt': '10:16:50', 'lbt': '10:16:50', 'zbc': 0}` | 正常收录 | 无 |
| `2026-12-22` | `{'lbc': 2, 'fbt': '00:00:00', 'lbt': '00:00:00', 'zbc': 0}`（池内共 32 只） | **缺失**（未收录当日成交行情） | 无 |
| `2026-12-23` | 不在涨停池 | **ST百傲**，`change = -9.98%`，`amount = 21,684,972` | 无 |

### 差异数学核对

- **首页 / `market_sentiment.py`**：使用东财 `getYesterdayZTPool` 实时返回的昨日涨停池（已自动排除 `603360`），有效匹配 **31 家**，均值 **`+1.8516%`**（显示 `+1.85%`）。
- **接力页 / `heat_relay.py`**：直接以 `2026-12-22` 的 `up_meta`（**32 只**，含 `603360`）关联 `2026-12-23` 全市场行情，均值 **`+1.4819%`**（显示 `+1.48%`）。
- 验算：`(31 × 1.8516% + (−9.98%)) / 32 = +1.48186% ≈ +1.48%`。

### 修复方案（不硬编码剔除任何个股）

- 在 [`compute_relay`](../src/ai_quant_assistant/research/heat_relay.py) 中新增通用异常结转检测 `_detect_yzt_anomalies()`：当股票存在于 `T-1` 涨停池，且**同时满足**「不在非空 `T-1` 成交行情中 (`absent_in_prev_quotes`)」与「封板时间为 `00:00:00` (`zero_seal_time`) 或连板数较 `T-2` 未递增 (`prev_lbc_stalled_*`)」时，标记为结转异常并输出 `anomaly_evidence`。
- `yesterday_zt_summary` 同时保留：
  - 原始池口径：`raw_target_count`、`raw_valid_count`、`raw_mean`、`raw_median`
  - 可比口径（剔除上述通用异常证据后）：`comparable_target_count`、`comparable_valid_count`、`comparable_mean`、`comparable_median`、`excluded_anomalies`
  - 说明文本：`discrepancy_note`
- 接力页 UI 同步展示原始/可比均值对照与异常证据表，绝不静默删改原始池或历史快照。

---

## 2. P1-5：失败分区与阻断级质量规则排查

只读核查 `/var/lib/ai-quant/data/catalog.duckdb` 实际状态如下：

| 表 / 维度 | 总量统计 | 当前活跃 vs 历史遗留 | 根因与处置建议 |
|---|---|---|---|
| `financial_sync_partition` | `published=1,101`，累计 `failed=89` | **当前活跃：2 个分区**（每日重复失败，含 `2026-12-23`） | 涉及 `SSE.601318:2026-01-01:2026-12-23`、`SSE.600022:2025-08-26:2025-12-31`。报错均为 `financial version conflict: changed facts require a separately verified publication time; historical version retained`。这是保护性版本冲突拦截（保留历史版本，非网络故障），需人工核验重述公告披露时间后再决定是否发布新版。 |
| `dq_result`（blocking） | **40 条**，涉及 **6 个 `object_key`** | **历史遗留**（最后检查 `2026-12-04`） | **全部 40 条均为 `positive_prices`**，集中于 3 只高分红老股的早期 qfq 分区：`SZSE.000858`（2012/2015）、`SZSE.000333`（2014/2015/2016）、`SZSE.300750`（2018）。属前复权数学在极早期年份产生负价的已知历史现象。 |
| `sync_partition` | `published=5,898`，`failed=40` | **历史遗留**（`2026-10-13` ~ `2026-12-04`） | 精确对应上述 **6 个** 早期 `qfq` 分区，与 40 条 blocking DQ 完全重合。 |
| `research_sync_partition` | `published=5,249`，`planned=118`，`failed=98` | **历史遗留**（`2026-09-01` ~ `2026-10-21`） | 全部为 `announcement` 旧版 `report_year` 重复列错误，近期未再新增。 |

> **「50 个失败同步分区」根因已确认并修复**：`storage/monitoring.py` 的 `quality()` 将三张分区表（`sync_partition=40` + `research_sync_partition=98` + `financial_sync_partition=89` = **累计 `227` 条**）`UNION ALL` 后执行 `ORDER BY 5 DESC LIMIT 50`，而 `web/static/workbench.js` 直接用 `failedPartitions.length` 展示为「`50` 个分区需要处理」。现已补充精确总数 `failed_partition_total`、分表计数 `failed_partition_counts` 与截断标记 `failed_partitions_truncated`，前端改为展示「累计 227 条失败记录（仅展示最近 50 条）」。

---

## 3. P1-6：`16:00` 应用调度 vs `18:30` 系统定时器重复执行审计与统一设计

### 现状

| 调度源 | 触发周期（北京时间） | 执行内容 | `2026-12-23` 实测结果 |
|---|---|---|---|
| DuckDB `daily_sync_schedule` | 每日 `16:00`（`every_day`） | `["incremental_sync", "market_heat", "gold_price", "security_master"]` | `16:00:03` 启动 → `16:06:55` 结束（`partial`：`financial_metric` 2 个冲突分区） |
| Systemd `ai-quant-sync.timer` | 工作日 `Mon..Fri 18:30`（`RandomizedDelaySec=5min`） | `ai-quant ops sync`（含 `incremental_sync`） | `18:30:59` 启动 → `18:35:47` 退出码 `1`（重复执行同一批 `financial_metric` 冲突分区，耗时 3m37s CPU） |
| Systemd `ai-quant-backup.timer` | 每日 `02:30` | DuckDB 备份 | 独立运行，已累积 **60 个 `.duckdb` 文件（16G）** |

**结论**：工作日存在明确的 `incremental_sync` 双重执行（`16:00` 与 `18:30` 重复运行同一同步链路及同一失败财务分区）。

### 推荐统一调度设计（单主控原则，未修改生产配置）

| 时间（北京时间） | 唯一执行方 | 目标与日历口径 | 默认状态 |
|---|---|---|---|
| `15:30`（或保留现有 `16:00`） | 应用内 `daily_sync_schedule` | 收盘采集 `market_heat` + `gold_price` + `security_master` | 保持用户现有配置 |
| `16:00` | 应用内 `heat_schedule`（缺项重试） | 仅重试当日归档缺项（不重跑 `incremental_sync`） | 默认关闭，需用户确认开启 |
| `18:30` | **唯一**盘后同步入口（二选一：保留 `ai-quant-sync.timer` **并从** `daily_sync_schedule` 移除 `incremental_sync`；或关闭 `ai-quant-sync.timer` 由 `daily_sync_schedule` 统一托管） | 交易日执行 `incremental_sync`（含 `benchmark_daily_bar` 当日同步核验） | 建议二选一收口，避免双跑 |
| `22:00` | 应用内 `heat_schedule` | 独立舆情（按自然日开关及已选渠道） | 默认关闭 |
| `23:00` / `02:30` | 归档增量备份（独立于 DuckDB 备份） + DuckDB 保留策略裁剪 | 避免与 `ai-quant-backup.timer` 重复或撑爆磁盘 | 默认关闭，须先配置保留天数 |

---

## 4. P1-8：市场广度沪深 300 缺失与行业覆盖不足说明

### 生产实测现状

- **`published_daily_bar`（`qfq`）**：仅 **13 只** 证券有完整历史（`2012-01-04` ~ `2026-12-23`，`3,636` 个交易日），相对于 `security_master` 在库 **`5,591` 只** 证券，**覆盖率仅 `0.23%`**。
  - 修复后，覆盖率 `< 70%` 时首页与情绪周期同期证据强制显示 **「样本不足」**，详情页保留原始分子/分母/覆盖率；`70%–90%` 提示 **「覆盖不足」**。
- **`benchmark_daily_bar`（沪深 300）**：`benchmark_master` 存在 `INDEX.csi000300`（`symbol='csi000300'`），共 `3,635` 行，日期区间 **`2012-01-04` ~ `2026-12-22`**，**滞后 1 个交易日**（缺少 `2026-12-23`）；而 `market-heat-v1/2026-12-23.parquet` 已通过腾讯行情取得沪深 300 当日 `-0.68%` 快照。
  - 代码已增加 `benchmark_status='lagging'`、`benchmark_latest_date` 与明确提示，不再让用户误以为索引配置损坏；**未把快照来源悄悄混入本地历史基准序列**。
- **行业数据**：`security_master.industry` 非空为 **`0 / 5,591`**，`security_industry_history` 为 **`0` 行**（历史行业覆盖 **`0%`**）。
  - 免费可用候选源与历史口径：
    - 东财 / AkShare 行业板块成分表可获取**当前**行业归属（只能写入 `security_master.industry` 作参考，**严禁冒充历史 PIT 行业**）。
    - 如需真实历史行业上涨占比，必须自当日开始按交易日持续采集并记录 `knowledge_time` 与 `published_at` 至 `security_industry_history`，逐日积累。

---

## 5. P1-10：全市场 `5,591` 只历史日线补齐与磁盘容量评估

### 生产服务器现状（`lavm-acju1z5i78`）

- 内存：`1.9 GiB RAM` + `2.0 GiB Swap`
- 磁盘：总计 `39G`，已用 **`31G`**，剩余 **`6.9G`（使用率 `82%`）**
- 主要占用：
  - `/var/lib/ai-quant/backups`：**`16G`（60 个 `.duckdb` 文件）** ← 首要空间占用项
  - `/var/lib/ai-quant/data`：`904M`
  - `/var/lib/ai-quant/artifacts`：`100M`

### 扩容与补齐规模估算（基于 `67363f1` 已实测 `5,000 × 252` 基准）

- 已实测 `5,000 × 252`（单 `qfq`）：DuckDB 增长 `~72 MB`，90 日广度查询耗时 `2.32s`，覆盖扫描 `0.12s`，峰值 RSS `334.5 MB`（2 GB 内存机器可执行）。
- 推算 `5,591 × 252`（`qfq` + `none` + 原始 Parquet 缓存）：
  - 主库新增约 `160–250 MB`
  - Parquet 原始缓存新增约 `200–400 MB`
  - 单次全市场 252 日合计新增约 **`0.4–0.65 GB`**
  - **关键风险在备份放大**：若维持当前 **60 份全量 `.duckdb` 备份不裁剪**，每份备份同步增长后将达到 `~25–30 GB`，**必然耗尽当前 `6.9G` 剩余空间**。

### 分批实施建议（未自动执行，需人工确认）

1. **前置条件（必做）**：先配置 DuckDB 备份保留策略（如保留最近 7 份日备 + 4 份周备，或迁移备份至对象存储/独立盘），释放磁盘至 `>= 18G` 可用。
2. **阶段一（小批验证）**：在 `/market/heat/breadth` 确认计划（`incremental`，每批 `50` 只，`252` 日），手工执行 1–2 批，观测接口限流、内存峰值与磁盘增量。
3. **阶段二（分批推进）**：优先按市值/流动性或宽基成分股分批补齐（例如沪深 300 → 中证 500 → 中证 1000 → 其余 A 股），避免单次长时间占用 2 GB 主机与触发上游封禁。
4. **阶段三（归档与增量维护）**：对历史 `legacy-v1` 收盘快照（`2026-12-16`、`2026-12-21..23`）可在需要时用 `repair_archive` 生成独立 `market-archive-v1` 归档版本（不覆盖旧文件），并在确认磁盘余量后启用 `heat_archive` 增量备份。

---

## 6. 本轮遗留 `legacy-v1` 快照状态

生产 `market-archive-v1/close` 目前为空；现有 4 天收盘快照均为 `legacy-v1`：
- `2026-12-16.parquet`
- `2026-12-21.parquet`（`up_meta=86`, `zb=31`, `down=10`, `yzt_chg=+3.0132%`）
- `2026-12-22.parquet`（`up_meta=32`, `zb=28`, `down=22`, `yzt_chg=-1.5973%`）
- `2026-12-23.parquet`（`up_meta=32`, `zb=18`, `down=24`, `yzt_chg=+1.8516%`）

修复 P0-2 后，质量页将按真实落盘字段输出结构化 `missing_codes` / `required_missing_codes`（不再依赖中文文案精确匹配），使 `legacy-v1` 的缺失字段与分来源完整率严格一致。
