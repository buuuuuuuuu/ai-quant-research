# MARKET-HEAT-10B 全市场数据完整性运维与切换方案

本文档覆盖 **2 GB 内存服务器容量与性能评估、免费行业分类数据源调研、统一每日调度切换方案（暂不修改生产配置）、生产部署、首次小批量补齐、监控与回滚指引**。

> 安全边界：本阶段仅交付代码与测试，**未执行**生产全市场回补、删除生产备份、修改生产调度或部署生产服务器。

---

## 1. 生产基线与 2 GB 内存容量评估

基于只读基线（`117.72.83.67`）：
- **硬件**：`1.9 GiB` RAM + `2.0 GiB` Swap，磁盘 `39 GiB`（已用 `31 GiB` / 可用 `6.9 GiB`，占用 `82%`）
- **备份目录**：`/var/lib/ai-quant/backups` 约 `16 GiB`（60 份 `.duckdb` 备份）
- **覆盖基线**：`published_daily_bar (qfq)` 覆盖 `13/5591` 只，`benchmark_daily_bar (INDEX.csi000300)` 滞后 1 个交易日，`security_master.industry` `0/5591`，`security_industry_history` `0` 行，`market-archive-v1/close` 为空（4 份 `legacy-v1` 快照）

### 全市场补齐（5591 只 × 252 个交易日）估算
- 总行数：`5591 × 252 ≈ 1,408,932` 行（按 `qfq` 单复权口径）
- 单批规模：默认 **50 只/批**（共约 **112 批**），单批 `~12,600` 行
- DuckDB + Parquet 预计新增体积：约 **`180–350 MB`**（含 WAL 与压缩后分区 Parquet）
- 峰值内存：单批分片写入，配合 `operation_lock` 串行化，峰值 RSS 可控在 **`~256–420 MB`**（适配 `1.9 GiB RAM + 2.0 GiB Swap`）
- 磁盘预算保护：`check_backfill_disk_budget()` 在执行前强制校验 `free_bytes >= estimated_new_bytes + (db_bytes + estimated_new_bytes) + 1024 MB`。若空间不足返回 HTTP `507` 阻止补齐。

### 备份保留策略（GFS，默认不自动删除）
- 推荐策略：**保留最近 7 份日备份 + 4 份周备份**（`keep_daily=7, keep_weekly=4`），且 **始终保护最近一次通过 SHA-256 与 Schema 校验的备份**。
- 操作流程：先在 `/market/heat/quality` 点击 **预览旧备份清理**（`apply=false`），核对预计释放空间与保留清单后，再二次确认执行清理（`apply=true, confirm=true`）。
- 60 份历史全量备份按 `7 日 + 4 周` 收敛至 `≤11` 份后，预计可释放 **`~12–13 GiB`** 磁盘空间，将磁盘占用从 `82%` 降至 **`~50%`**。

---

## 2. 免费行业分类数据源调研

| 数据源 | 免费可用性 | 字段完整性 | 历史 PIT | 结论 |
| --- | --- | --- | --- | --- |
| 东方财富 `push2` 行业板块接口 | 免费，无需 Key | 板块代码/名称/成分股 | 仅当日快照 | **主源**（`eastmoney:industry_board`） |
| 本地 `market-heat-v1/*.parquet` | 离线零网络 | 板块与成员映射 | 仅已采集日期 | **离线优先备用**（`local:market-heat-v1`） |
| AkShare `stock_board_industry_em` | 免费 | 同东财行业口径 | 仅当日快照 | **兜底备用**（`akshare:stock_board_industry_em`） |
| 新浪行业分类页面 | 免费但 HTML 易变、频控严、命名与东财不一致 | 部分覆盖 | 仅当日快照 | **暂不接入**，避免混用两套行业体系 |

**口径红线**：所有写入 `security_industry_history` 的记录均强制标记 `history_mode='observed_snapshot'`，`effective_from = as_of`，`published_at = knowledge_time = fetched_at`。`fetched_at < as_of` 会直接抛出 `ValueError`，**严禁回填伪造历史行业归属**。

---

## 3. 统一每日调度切换方案（暂不修改生产配置）

### 现状冲突
- 应用内每日调度：`16:00` 触发 `daily_scheduled_sync`（含 `incremental_sync`、`market_heat` 等）
- 系统定时器：`ai-quant-sync.timer` 在 `18:30` 再次执行全套 `sync`

### 切换方案（由运维窗口人工执行）
1. **统一入口（当前版本为单时间点触发）**：以应用内 `daily_scheduled_sync` 作为唯一收盘后主调度，按交易日历在 **单一时间点（建议 `16:00` 北京时间）** 顺序执行以下目标：
   `security_master` → `incremental_sync`（含 `INDEX.csi000300` 基准及时性核查）→ `market_heat`（收盘归档六域）→ `industry_snapshot`（当日时点 `observed_snapshot`，禁止旧快照冒充当日）→ 可选 `market_vote` / `market_forum` / `gold_price`。
   > 注：当前 `daily_scheduled_sync` 为单时间点配置，**不支持**为每个子任务配置独立触发时间。如需晚间独立舆情，请使用 `/market/heat/quality` 中独立的 `live_opinion` 调度开关。
2. **停用重复的 `18:30` 系统定时器**：原 `ai-quant-sync.timer` 停用或仅保留为人工触发补偿单元（由运维窗口手动执行，本 PR 未修改生产配置）。
3. **代码级去重与 `force` 语义**（已上线于 10B 修订）：
   - `force=false`（默认）：同时适用于**应用定时、手动补偿和 `systemd` 独立 `IncrementalSyncService` 同步**，同日已成功执行的数据集自动跳过（`deduplicated_targets`）。
   - `force=true`：仅用于人工明确需要**强制重跑**某个数据集时覆盖同日去重。
   - `partial_targets` 与 `failed_targets` 严格互斥，不再重复计数。
   - 手动按数据集补偿执行示例：`POST /api/v1/ops/schedule/run-now` 传入 `{"confirm": true, "targets": ["incremental_sync"], "force": true}`。
4. **验证命令（仅只读核查）**：
   ```bash
   systemctl list-timers --all | grep ai-quant
   journalctl -u ai-quant-sync.service -n 50 --no-pager
   ```

---

## 4. 生产部署、首次小批量补齐与监控步骤

### 4.1 合并验收后部署（真实服务器路径）
- 应用目录：`/opt/ai-quant/app`
- 虚拟环境：`/opt/ai-quant/app/.venv/bin/python`
- 数据库路径：`/var/lib/ai-quant/data/catalog.duckdb`
- 备份目录：`/var/lib/ai-quant/backups`
```bash
ssh root@117.72.83.67
/opt/ai-quant/app/deploy/scripts/update-production-from-git.sh
```
> 升级脚本保留 Schema `v23` 并自动生成升级前备份。

### 4.2 清理旧备份预演（推荐先释放磁盘）
1. 打开 `/market/heat/quality` → **服务器容量与备份保留** → 点击 **预览旧备份清理**。
2. 核对受保护的最近已校验备份 ID、保留清单（7 日备 / 4 周备）及预计释放空间。
3. 人工二次确认后再执行清理。

### 4.3 首次小批量历史日线补齐（建议先跑 1–2 批验证）
1. 打开 `/market/heat/breadth` → 确认 **磁盘可用空间满足要求**。
2. 模式选择 `增量补齐（仅缺口）`，每批保持 **`50`** 只，点击 **确认补齐计划**（不会联网）。
3. 勾选 **允许联网同步**，点击 **执行下一批** 先完成 1 批（50 只）。
4. 观察 **数据覆盖进度面板**（成功 / 失败 / 跳过原因分类、当前批次、剩余批次、最近执行时间）及服务器内存：
   ```bash
   free -h && df -h /var/lib/ai-quant
   ```
5. 确认稳定后再决定是否点击 **后台继续**（随时可点击 **暂停** 优雅停止）。

### 4.4 监控与异常治理
- `/api/v1/ops/capacity`：监控磁盘、DB、缓存与备份占用
- `/api/v1/ops/quality?dataset=financial_metric`：区分 **累计失败、当前活跃失败、已恢复失败** 及独立隔离的 **财务版本冲突**（严禁绕过不可变版本保护）
- `/api/v1/market-heat/quality/archive-audit`：核查 `stocks`、`trade_status`、`zt_pool`、`dt_pool`、`zb_pool`、`yesterday_zt` 六域完整性

---

## 5. 回滚方案
1. 停止当前后台补齐（点击 `/market/heat/breadth` 的 **暂停**）。
2. 如需回滚代码版本：使用升级前备份或 `git checkout <previous-main-sha>` 重启服务。
3. 数据库 Schema 保持 **`v23`** 未变，无需数据库降级。
