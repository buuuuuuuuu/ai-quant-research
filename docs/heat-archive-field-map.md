# 市场热度归档字段对照与盘点（第六期 · MARKET-HEAT-06）

> 本文档说明 `market-archive-v1/` 的字段口径、恢复校验与调度模板。未对生产环境执行联网盘点时，请使用下方只读命令自行核对。

## 1. 字段对照表

| 字段 | 来源 | 是否已落盘 | 保存位置 | 缺失含义 | 可回补区间 | 下游指标 |
| --- | --- | --- | --- | --- | --- | --- |
| 全市场个股收盘价与涨跌幅 | 东方财富 push2 / 数据中心备用 | 是 | `market-archive-v1/close/{day}/v*.parquet` & `market-heat-v1/{day}.parquet` | 未采集或当日时间戳未过 15:00（不代表停牌） | 当日收盘后；历史日线由本地目录补齐 | 市场广度、昨日涨停逐股收益、赚钱效应 |
| 当日证券范围与交易状态 | 东方财富行情列表（含 ST 标记） | 是 | `market-archive-v1/close/{day}/v*.parquet` | 无法区分停牌与漏采时记 `unknown` | 不可用今日名单反推历史 | 市场广度分母、短线接力去向 |
| 涨停池明细（首封、末封、开板次数、封单金额及单位） | `getTopicZTPool` | 是 | `market-archive-v1/close/{day}/v*.parquet` & `market-sentiment-v1` `up_meta` | 整池未采集或未入池；`seal_unit="元"`，与成交额分开 | 仅近期，不可用日线估算 | 连板梯队、晋级率、封板质量与回封占比 |
| 炸板池明细（首封、开板次数） | `getTopicZBPool` | 是 | `market-archive-v1/close/{day}/v*.parquet` & `market-sentiment-v1` `zb` | 整池未采集或未炸板 | 通常近 30 交易日 | 封板率、昨日炸板收益 |
| 跌停池明细（价格、封单金额、连跌天数） | `getTopicDTPool` | 是 | `market-archive-v1/close/{day}/v*.parquet` & `market-sentiment-v1` `down_codes` | 整池未采集或未入池 | 仅近期 | 跌停延续率、亏钱效应 |
| 昨日涨停股今日逐股涨跌幅 | `getYesterdayZTPool` + 当日有效行情 | 是 | `market-archive-v1/close/{day}/v*.parquet` | 未采集或未匹配到行情，禁止均值反推 | 依赖相邻交易日快照 | 赚钱效应、昨日首板/连板收益 |
| 涨停原因文本 | 暂无免费可靠源 | 否（预留） | `reason` / `reason_source` 留空 | `hybk` 为所属行业，不等同于涨停原因 | 暂无 | 仅作展示备注 |
| 晚间独立舆情与关注度 | 百度投票 / 雪球讨论 / 股吧抽样（默认关闭） | 是 | `market-opinion-live-v1/` & `market-attention-v1/` | 未启用或失败，与收盘结果隔离 | 实时榜不可回填 | 投资者行为、同期证据 |

## 2. 只读盘点与恢复演练

未连接生产环境前，请勿宣称已核验生产历史。可在服务器或本地以只读方式运行：

```bash
python scripts/inventory_heat_archive.py --cache-dir /var/lib/ai-quant/data/cache --manifest --drill
```

- 仅读取 `market-heat-v1`、`market-boards-v1`、`market-sentiment-v1`、`market-attention-v1`、`market-opinion-v1`、`market-opinion-live-v1`、`market-archive-v1`。
- `--drill` 会在隔离临时目录复制全部归档文件并核对行数与 SHA-256 校验值，不改动原目录与 DuckDB。
- 网页入口 `/market/heat/quality` 支持只读查看完整率（应采 / 完整 / 部分 / 缺失；日历未知时不计算伪精确比例）及手动确认恢复校验。

## 3. 备份与回滚

- `market-archive-v1/` 位于 `AI_QUANT_CACHE_DIR` 下，不随普通缓存清理；**备份时请与 DuckDB 主库一并备份**。
- 每个 `(channel, day)` 目录保留 `v1.parquet`、`v2.parquet`……，重跑不会覆盖已完整的成功版本，修订追加新版本。
- 回滚：移除新增页面入口或切回前一分支即可，不改动任何既有 DuckDB Schema 或旧快照文件。

## 4. 调度模板（北京时间 · 默认关闭）

| 时间 | 名称 | 日历 | 说明 |
| --- | --- | --- | --- |
| 15:30 | 收盘归档 | 交易日 | 采集收盘行情、全量板块、涨跌停/炸板明细与归档 |
| 16:00 | 缺项重试 | 交易日 | 仅重试缺项，不覆盖完整版本 |
| 18:00 | 盘后补充 | 交易日 | 盘后修订或本地日线广度检查（需确认） |
| 22:00 | 独立舆情 | 自然日 | 按既有开关执行，与收盘归档隔离 |
| 23:00 | 归档校验与备份 | 自然日 | 注意避免与已有 `ai-quant-backup.timer` 重复备份 |
