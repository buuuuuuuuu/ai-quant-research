"""Manual calendar-day observations, independent of immutable closing snapshots."""

import json
import logging
from datetime import date

import pyarrow.parquet as pq

from ai_quant_assistant.providers import market_opinion as opinion
from ai_quant_assistant.providers.market_attention import AttentionFeed
from ai_quant_assistant.providers.market_heat import FEED_ERRORS, FeedError, _reason
from ai_quant_assistant.storage.locks import InterProcessFileLock
from ai_quant_assistant.storage.market_heat import HeatStore, _atomic_write

LABELS = {"vote": "百度投票", "snowball": "雪球讨论", "forum": "股吧抽样"}
log = logging.getLogger(__name__)


class LiveOpinionStore:
    def __init__(self, heat: HeatStore):
        self.heat = heat
        self.root = heat.root.parent / "market-opinion-live-v1"
        self.lock = InterProcessFileLock(self.root / ".update", description="舆情采集正在进行")

    def path(self, day):
        return self.root / (date.fromisoformat(day).isoformat() + ".parquet")

    def dates(self):
        return sorted(p.stem for p in self.root.glob("????-??-??.parquet"))

    def read(self, day=None):
        dates = self.dates()
        today = opinion.now().date().isoformat()
        selected = day or (dates[-1] if dates else today)
        return dict(day=selected, dates=dates, today=today, sources=self.sources(selected))

    def sources(self, selected):
        path = self.path(selected)
        sources = {}
        if path.exists():
            record = json.loads(pq.read_metadata(path).metadata[b"live"])
            if record["day"] != selected:
                raise FeedError("舆情快照日期异常")
            sources = record["sources"]
        return sources

    def _fetch(self, kind, day, report):
        if kind == "vote":
            return opinion.collect_vote()
        if kind == "snowball":
            return AttentionFeed(day).discussion()
        archive = max((d for d in self.heat.dates() if d <= day), default=None)
        if not archive:
            raise FeedError("没有可用于选股的行情，请先在交易日采集一次收盘快照")
        codes, method = self.heat.forum_sample(archive, allow_turnover=True)
        if not codes:
            raise FeedError("最近行情缺少可抽样股票")
        result = self.heat.sample_forum(day, codes, {}, report)
        result.pop("samples", None)
        return dict(result, snapshot_day=archive, method=method)

    def collect(self, day, selected, report):
        # Never reuse an earlier tick's counts when refreshing today's sample.
        with self.lock.hold(timeout_seconds=0):
            sources = self.read(day)["sources"]
            stages = {}
            for kind in selected:
                if opinion.now().date().isoformat() != day:
                    raise FeedError("舆情采集已跨日，请重新更新。已保存的记录保留。")
                report("读取" + LABELS[kind])
                try:
                    result = self._fetch(kind, day, report)
                except FEED_ERRORS as exc:
                    result = {"error": _reason(exc)}
                except Exception:
                    log.exception("Live opinion failed: %s", kind)
                    result = {"error": "来源不可用，请稍后重试"}
                stamp = opinion.now()
                if stamp.date().isoformat() != day:
                    raise FeedError("舆情采集已跨日，当前来源未保存。")
                observed = stamp.isoformat(timespec="seconds")
                status = "ready"
                if result.get("error"):
                    status = "partial" if result.get("count") else "failed"
                stages[kind] = status
                old = sources.get(kind, {})
                if status != "ready" and (
                    old.get("status") == "ready"
                    or (old.get("count") or 0) > (result.get("count") or 0)
                ):
                    sources[kind] = dict(old, last_error=result["error"], attempted=observed)
                else:
                    sources[kind] = dict(result, status=status, observed=observed)
                _atomic_write(
                    self.root,
                    self.path(day),
                    [{"day": day}],
                    b"live",
                    dict(day=day, sources=sources),
                )
            return stages
