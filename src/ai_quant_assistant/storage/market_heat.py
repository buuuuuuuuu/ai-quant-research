"""Versioned daily display snapshots. Atomic Parquet publication outside the research catalog."""

import json
import logging
import re
from datetime import date, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from ai_quant_assistant.providers import market_opinion as opinion
from ai_quant_assistant.providers.market_attention import AttentionFeed
from ai_quant_assistant.providers.market_heat import (
    FEED_ERRORS,
    SHANGHAI,
    FeedError,
    HeatFeed,
    _reason,
)
from ai_quant_assistant.research.market_attention import calculate_attention, turnover
from ai_quant_assistant.research.market_heat import compute
from ai_quant_assistant.research.market_sentiment import (
    compute_boards,
    compute_sentiment,
    pick_extra_concepts,
)
from ai_quant_assistant.storage.heat_archive import HeatArchiveStore
from ai_quant_assistant.storage.heat_schedule import HeatScheduleStore
from ai_quant_assistant.storage.locks import InterProcessFileLock

SUMMARY = ("key", "kind", "name", "score", "weight", "amount", "change", "excess", "up", "count")
BOARD_SUMMARY = (
    "key",
    "kind",
    "code",
    "name",
    "score",
    "weight",
    "amount",
    "change",
    "excess",
    "turnover",
    "adv",
    "dec",
    "count",
    "is_stat",
    "quadrant",
    "delta5",
    "streak",
    "top10",
    "has_detail",
    "leader_name",
    "leader_code",
    "leader_change",
)
SENTIMENT_SUMMARY = (
    "day",
    "score",
    "weight",
    "adv",
    "dec",
    "up_count",
    "down_count",
    "zb_count",
    "max_lbc",
    "seal_rate",
    "yesterday_zt_change",
    "amount",
    "amount_ratio",
)


BOARD_SCHEMA = pa.schema(
    [
        ("key", pa.string()),
        ("kind", pa.string()),
        ("code", pa.string()),
        ("name", pa.string()),
        ("score", pa.float64()),
        ("weight", pa.int64()),
        ("amount", pa.float64()),
        ("change", pa.float64()),
        ("excess", pa.float64()),
        ("turnover", pa.float64()),
        ("adv", pa.int64()),
        ("dec", pa.int64()),
        ("count", pa.int64()),
        ("is_stat", pa.bool_()),
        ("quadrant", pa.string()),
        ("delta5", pa.float64()),
        ("streak", pa.int64()),
        ("top10", pa.bool_()),
        ("has_detail", pa.bool_()),
        ("leader_name", pa.string()),
        ("leader_code", pa.string()),
        ("leader_change", pa.float64()),
        ("day", pa.string()),
        ("payload", pa.string()),
    ]
)

SENTIMENT_SCHEMA = pa.schema(
    [
        ("day", pa.string()),
        ("score", pa.float64()),
        ("weight", pa.int64()),
        ("adv", pa.int64()),
        ("dec", pa.int64()),
        ("up_count", pa.int64()),
        ("down_count", pa.int64()),
        ("zb_count", pa.int64()),
        ("max_lbc", pa.int64()),
        ("seal_rate", pa.float64()),
        ("yesterday_zt_change", pa.float64()),
        ("amount", pa.float64()),
        ("amount_ratio", pa.float64()),
        ("payload", pa.string()),
    ]
)


def _atomic_write(
    root: Path,
    target: Path,
    records: list[dict],
    meta_key: bytes,
    metadata: dict,
    schema: pa.Schema | None = None,
):
    table = pa.Table.from_pylist(records, schema=schema).replace_schema_metadata(
        {meta_key: json.dumps(metadata, ensure_ascii=False).encode()}
    )
    root.mkdir(exist_ok=True, parents=True)
    with NamedTemporaryFile(dir=root, delete=False) as temp:
        tmp = Path(temp.name)
    try:
        pq.write_table(table, tmp, compression="zstd", row_group_size=256)
        if pq.read_metadata(tmp).num_rows != len(records):
            raise ValueError("快照校验失败")
        tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)


class BoardStore:
    def __init__(self, cache):
        self.root = cache / "market-boards-v1"

    def dates(self):
        return sorted(p.stem for p in self.root.glob("????-??-??.parquet"))

    def path(self, day):
        return self.root / (date.fromisoformat(day).isoformat() + ".parquet")

    def save(self, snapshot, *, detail_keys=()):
        day = snapshot["date"]
        quotes = snapshot.get("board_quotes") or []
        if not quotes:
            return
        dates = [d for d in self.dates() if d < day]
        past = []
        for d in dates[-20:]:
            prior = pq.read_table(
                self.path(d),
                columns=["key", "amount", "turnover", "score", "top10"],
                use_threads=False,
            )
            past.append({r["key"]: r for r in prior.to_pylist()})
        rows = compute_boards(
            quotes,
            snapshot["benchmark"],
            past,
            detail_keys=detail_keys,
            extra_members=snapshot.get("extra_members"),
        )
        metadata = dict(
            date=day,
            source=snapshot.get("source", "东方财富"),
            observed=datetime.now(SHANGHAI).isoformat(timespec="seconds"),
            benchmark=snapshot["benchmark"],
            industry_count=sum(1 for r in rows if r["kind"] == "industry"),
            concept_count=sum(1 for r in rows if r["kind"] == "concept"),
            stat_count=sum(1 for r in rows if r["is_stat"]),
            warnings=snapshot.get("warnings", []),
            version="v1",
        )
        records = [
            {
                **{k: r[k] for k in BOARD_SUMMARY},
                "day": day,
                "payload": json.dumps(
                    {"parts": r["parts"], "members": r["members"]},
                    ensure_ascii=False,
                    allow_nan=False,
                ),
            }
            for r in rows
        ]
        records.sort(key=lambda r: r["key"])
        _atomic_write(self.root, self.path(day), records, b"boards", metadata, schema=BOARD_SCHEMA)

    def rows(self, day):
        path = self.path(day)
        meta = json.loads(pq.read_metadata(path).metadata[b"boards"])
        rows = pq.read_table(path, columns=list(BOARD_SUMMARY), use_threads=False).to_pylist()
        return meta, rows

    def detail(self, key, dates):
        existing = [str(self.path(d)) for d in dates if self.path(d).exists()]
        if not existing:
            return {}
        with duckdb.connect(config={"threads": 1, "memory_limit": "96MB"}) as con:
            result = con.execute(
                "SELECT day, payload FROM read_parquet(?, union_by_name=true) WHERE key=? ORDER BY day",
                [existing, key],
            ).fetchall()
        return {d: json.loads(payload) for d, payload in result}


class SentimentStore:
    def __init__(self, cache):
        self.root = cache / "market-sentiment-v1"

    def dates(self):
        return sorted(p.stem for p in self.root.glob("????-??-??.parquet"))

    def path(self, day):
        return self.root / (date.fromisoformat(day).isoformat() + ".parquet")

    def save(self, snapshot):
        day = snapshot["date"]
        dates = [d for d in self.dates() if d < day]
        past = []
        for d in dates[-20:]:
            prior = pq.read_table(self.path(d), columns=["amount"], use_threads=False)
            past.extend(prior.to_pylist())
        result = compute_sentiment(snapshot, past)
        metadata = dict(
            date=day,
            source=snapshot.get("source", "东方财富"),
            observed=datetime.now(SHANGHAI).isoformat(timespec="seconds"),
            warnings=snapshot.get("warnings", []),
            version="v1",
        )
        up = snapshot.get("up")
        up_meta = snapshot.get("up_meta")
        if up_meta is None and up is not None:
            up_meta = {c: {"lbc": v, "fbt": None, "lbt": None, "zbc": None} for c, v in up.items()}
        payload = {
            "parts": result["parts"],
            "summary": result["summary"],
            "enthusiasm": result["enthusiasm"],
            "up_meta": up_meta,
            "zb": snapshot.get("zb"),
            "down_codes": sorted(snapshot["down"].keys())
            if snapshot.get("down") is not None
            else None,
            "ranks": snapshot.get("ranks"),
            "rank_time": snapshot.get("rank_time"),
            "turnover": turnover(snapshot["stocks"]),
        }
        record = {
            "day": day,
            **{k: result[k] for k in SENTIMENT_SUMMARY if k != "day"},
            "payload": json.dumps(payload, ensure_ascii=False, allow_nan=False),
        }
        _atomic_write(
            self.root, self.path(day), [record], b"sentiment", metadata, schema=SENTIMENT_SCHEMA
        )

    def read(self, day):
        path = self.path(day)
        meta = json.loads(pq.read_metadata(path).metadata[b"sentiment"])
        row = pq.read_table(path, use_threads=False).to_pylist()[0]
        payload = json.loads(row.pop("payload"))
        return meta, {**row, **payload}

    def history(self, dates):
        existing = [str(self.path(d)) for d in dates if self.path(d).exists()]
        if not existing:
            return {}
        with duckdb.connect(config={"threads": 1, "memory_limit": "96MB"}) as con:
            rows = con.execute(
                "SELECT day, score, weight, adv, dec, up_count, down_count, zb_count, "
                "max_lbc, seal_rate, yesterday_zt_change, amount, amount_ratio "
                "FROM read_parquet(?, union_by_name=true) ORDER BY day",
                [existing],
            ).fetchall()
        cols = SENTIMENT_SUMMARY
        return {r[0]: dict(zip(cols, r, strict=True)) for r in rows}


class AttentionStore:
    """A single atomic daily file. Retry only missing sources under HeatStore's lock."""

    def __init__(self, cache):
        self.root = cache / "market-attention-v1"

    def path(self, day):
        return self.root / (date.fromisoformat(day).isoformat() + ".parquet")

    def summary(self, day):
        path = self.path(day)
        if not path.exists():
            return {}
        return json.loads(pq.read_metadata(path).metadata[b"attention"])

    def read(self, day, field):
        path = self.path(day)
        if not path.exists():
            return {}
        return json.loads(pq.read_table(path, columns=[field], use_threads=False)[field][0].as_py())

    def refresh(self, heat, day, report):
        previous = self.summary(day)
        sources = {s["key"]: s for s in previous.get("sources", []) if s["count"] is not None}
        feeds = self.read(day, "feeds")
        if len(feeds) == 5:
            return
        added, attempts, warnings = AttentionFeed(day).collect(report, existing=feeds)
        if datetime.now(SHANGHAI).date().isoformat() != day:
            raise ValueError("热情度采集跨日")
        if not attempts:
            return
        feeds.update(added)
        sources.update({s["key"]: s for s in attempts})
        _, sent = heat.sentiment.read(day)
        if not sent.get("ranks"):
            warnings.append("当日人气榜未采集")
        # Load only board payloads and stock summaries. No second quote request on retry.
        _, rows = heat.rows(day)

        def groups(path):
            if not path.exists():
                return []
            table = pq.read_table(
                path,
                columns=["key", "kind", "name", "payload"],
                filters=[("kind", "in", ["concept", "industry"])],
                use_threads=False,
            )
            result = table.to_pylist()
            for r in result:
                r["members"] = json.loads(r.pop("payload"))["members"]
            return result

        rows = [r for r in rows if r["kind"] == "stock"] + groups(heat.path(day))
        extra = groups(heat.boards.path(day))
        past = []
        dates = [d for d in heat.dates() if d < day][-60:]
        for d in dates:
            meta = self.summary(d)
            past.append(
                dict(
                    raw=meta.get("raw", {}),
                    shares=self.read(d, "shares") if d in dates[-5:] else {},
                )
            )
        summary, shares, boards = calculate_attention(rows, extra, feeds, sent, past)
        summary.update(
            date=day,
            version="v1",
            rank_time=sent.get("rank_time"),
            sources=list(sources.values()),
            warnings=warnings,
        )
        record = {
            k: json.dumps(v, ensure_ascii=False, allow_nan=False)
            for k, v in dict(feeds=feeds, shares=shares, boards=boards).items()
        }
        _atomic_write(self.root, self.path(day), [record], b"attention", summary)


class HeatStore:
    def __init__(self, cache):
        self.root = cache / "market-heat-v1"
        self.boards = BoardStore(cache)
        self.sentiment = SentimentStore(cache)
        self.attention = AttentionStore(cache)
        self.archive = HeatArchiveStore(cache)
        self.schedules = HeatScheduleStore(cache)
        self.last_archive_result: dict | None = None
        self.forum_lock = InterProcessFileLock(
            cache / "market-opinion-v1" / ".forum", description="股吧抽样正在进行"
        )
        self.lock = InterProcessFileLock(self.root / ".update", description="市场热度正在更新")

    def dates(self):
        return sorted(p.stem for p in self.root.glob("????-??-??.parquet"))

    def opinion(self, day, kind):
        if kind not in ("vote", "forum"):
            raise ValueError("未知观点来源")
        path = self.root.parent / "market-opinion-v1" / kind / self.path(day).name
        if not path.exists():
            return {"status": "unavailable"}
        return json.loads(pq.read_metadata(path).metadata[b"opinion"])

    def forum_sample(self, day, *, allow_turnover=False):
        _, rows = self.rows(day)
        groups = pq.read_table(
            self.path(day),
            columns=["key", "payload"],
            filters=[("kind", "=", "concept")],
            use_threads=False,
        )
        members = {r["key"]: json.loads(r["payload"])["members"] for r in groups.to_pylist()}
        for r in rows:
            if r["kind"] == "concept":
                r["members"] = members[r["key"]]
        ranks = (
            self.sentiment.read(day)[1].get("ranks") if self.sentiment.path(day).exists() else {}
        )
        codes = opinion.sample_codes(rows, ranks or {})
        if codes or not allow_turnover:
            return codes, "人气榜及热门概念"
        # Early heat archives may have neither a ranked list nor any concept members.
        stocks = [
            r
            for r in rows
            if r["kind"] == "stock"
            and r["key"].isascii()
            and len(r["key"]) == 6
            and r["key"].isdigit()
            and (r["amount"] or 0) > 0
        ]
        stocks.sort(key=lambda r: (-r["amount"], r["key"]))
        return [r["key"] for r in stocks[:10]], "成交额前 10（备用）"

    def sample_forum(self, day, codes, saved, report):
        # The scheduler may run alongside a manual weekend/weekday request.
        with self.forum_lock.hold(timeout_seconds=0):
            return opinion.collect_forum(day, codes, saved, report)

    def collect_opinion(self, day, kind, report):
        with self.lock.hold(timeout_seconds=0):
            if day != opinion.now().date().isoformat() or not self.path(day).exists():
                raise FeedError("请先采集当日收盘快照")
            saved = self.opinion(day, kind)
            if saved["status"] == "ready":
                return saved
            label = "上证指数投票" if kind == "vote" else "股吧抽样"
            report("读取" + label)
            try:
                if kind == "vote":
                    result = opinion.collect_vote()
                else:
                    codes, _ = self.forum_sample(day)
                    result = self.sample_forum(day, codes, saved.get("samples", {}), report)
            except FEED_ERRORS as exc:
                result = {**saved, "error": _reason(exc)}
            stamp = opinion.now()
            if stamp.date().isoformat() != day:
                raise FeedError("观点采集跨日，未保存")
            status = (
                "ready"
                if not result.get("error")
                else ("partial" if result.get("count") else "failed")
            )
            result.update(status=status, day=day, observed=stamp.isoformat(timespec="seconds"))
            path = self.root.parent / "market-opinion-v1" / kind / self.path(day).name
            _atomic_write(path.parent, path, [dict(day=day, status=status)], b"opinion", result)
            return result

    def _snapshot_from_local(self, day: str) -> dict:
        """Build a repair snapshot from existing local heat + sentiment snapshots (no network)."""
        meta, rows = self.rows(day)
        stocks = {}
        for r in rows:
            if r["kind"] == "stock":
                stocks[r["key"]] = dict(
                    name=r["name"],
                    change=r["change"],
                    amount=r["amount"],
                    trade_status="trading",
                    is_st=("ST" in str(r["name"] or "").upper()),
                )
        up = up_meta = down = dt_meta = zb = yzt = None
        warnings = list(meta.get("warnings") or [])
        if self.sentiment.path(day).exists():
            _, srow = self.sentiment.read(day)
            raw_um = srow.get("up_meta")
            if raw_um is not None:
                up_meta = raw_um
                up = {c: v["lbc"] for c, v in raw_um.items() if v.get("lbc")}
            raw_zb = srow.get("zb")
            if raw_zb is not None:
                zb = raw_zb
            raw_dn = srow.get("down_codes")
            if raw_dn is not None:
                down = {c: 1 for c in raw_dn}
                dt_meta = {c: {} for c in raw_dn}
        return dict(
            date=day,
            source=meta.get("source", "本地快照修复"),
            benchmark=meta.get("benchmark"),
            stocks=stocks,
            up=up,
            up_meta=up_meta,
            down=down,
            dt_meta=dt_meta,
            zb=zb,
            yesterday_zt=yzt,
            fetched_at=meta.get("observed") or datetime.now(SHANGHAI).isoformat(timespec="seconds"),
            warnings=warnings,
        )

    _ISO_DATETIME_RE = re.compile(
        r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?$"
    )

    @classmethod
    def _parse_valid_iso(cls, value: object) -> tuple[datetime, str] | None:
        if not isinstance(value, str):
            return None
        text = value.strip()
        if not text or not cls._ISO_DATETIME_RE.fullmatch(text):
            return None
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=SHANGHAI)
        return dt, text

    @classmethod
    def _later_iso(cls, base_val: object, supp_val: object) -> str | None:
        b_parsed = cls._parse_valid_iso(base_val)
        s_parsed = cls._parse_valid_iso(supp_val)
        if b_parsed is None:
            return s_parsed[1] if s_parsed is not None else None
        if s_parsed is None:
            return b_parsed[1]
        return s_parsed[1] if s_parsed[0] >= b_parsed[0] else b_parsed[1]

    @classmethod
    def _resolve_supplement_timestamps(
        cls,
        supplement: dict,
        *,
        fallback_time: str | None = None,
    ) -> tuple[str | None, str | None, list[str]]:
        """Validate supplement fetched_at/available_at (requiring explicit time component).

        On missing, date-only, or invalid timestamps with `fallback_time` provided,
        conservatively returns `fallback_time` and records warnings.
        """
        warnings_extra: list[str] = []
        raw_fetched = supplement.get("fetched_at")
        raw_avail = supplement.get("available_at")
        parsed_fetched = cls._parse_valid_iso(raw_fetched)
        parsed_avail = cls._parse_valid_iso(raw_avail)

        for field, raw_val, parsed_val in (
            ("fetched_at", raw_fetched, parsed_fetched),
            ("available_at", raw_avail, parsed_avail),
        ):
            is_missing = raw_val is None or (isinstance(raw_val, str) and not raw_val.strip())
            if is_missing:
                if fallback_time is not None:
                    warnings_extra.append(f"补采数据的 {field} 缺失，已保守使用本次修复时间")
            elif parsed_val is None:
                warnings_extra.append(
                    f"补采数据的 {field} 非法（须含明确时间部分），已保守使用本次修复时间"
                )

        supp_fetched = parsed_fetched[1] if parsed_fetched is not None else fallback_time
        if parsed_avail is not None:
            supp_avail = parsed_avail[1]
        elif fallback_time is not None:
            supp_avail = cls._later_iso(supp_fetched, fallback_time)
        else:
            supp_avail = supp_fetched
        if supp_fetched is not None:
            supp_avail = cls._later_iso(supp_avail, supp_fetched)
        return supp_fetched, supp_avail, warnings_extra

    @classmethod
    def _merge_snapshots(
        cls,
        base: dict,
        supplement: dict,
        *,
        fallback_time: str | None = None,
    ) -> dict:
        """Merge missing pools and stock fields from `supplement` into `base` without downgrading.

        Preserves original `market_time`, while advancing `fetched_at`/`available_at` to the
        real acquisition/availability time. When `fallback_time` is provided (e.g. during
        `repair_archive(snapshot_override=...)`), missing, date-only, or invalid supplement
        timestamps conservatively use `fallback_time` with warnings instead of inheriting old times.
        """
        merged = dict(base)
        for key in ("benchmark", "market_time"):
            if merged.get(key) is None and supplement.get(key) is not None:
                merged[key] = supplement[key]
        supp_fetched, supp_avail, warnings_extra = cls._resolve_supplement_timestamps(
            supplement, fallback_time=fallback_time
        )

        if supp_fetched is not None:
            merged["fetched_at"] = cls._later_iso(merged.get("fetched_at"), supp_fetched)
        if supp_avail is not None:
            merged["available_at"] = cls._later_iso(merged.get("available_at"), supp_avail)
        # Guarantee available_at is never earlier than fetched_at when both exist.
        if merged.get("fetched_at") is not None:
            merged["available_at"] = cls._later_iso(
                merged.get("available_at"), merged.get("fetched_at")
            )
        if supplement.get("source") and not merged.get("source"):
            merged["source"] = supplement["source"]
        if supplement.get("stocks"):
            b_stocks = dict(merged.get("stocks") or {})
            for code, s_row in supplement["stocks"].items():
                if code not in b_stocks:
                    b_stocks[code] = dict(s_row)
                else:
                    cur = dict(b_stocks[code])
                    for f, val in s_row.items():
                        if cur.get(f) is None or (f == "trade_status" and cur.get(f) == "unknown"):
                            if val is not None:
                                cur[f] = val
                    b_stocks[code] = cur
            merged["stocks"] = b_stocks
        for pool_key in ("up", "up_meta", "down", "dt_meta", "zb", "yesterday_zt"):
            if merged.get(pool_key) is None and supplement.get(pool_key) is not None:
                merged[pool_key] = supplement[pool_key]
            elif isinstance(merged.get(pool_key), dict) and isinstance(
                supplement.get(pool_key), dict
            ):
                pool_merged = dict(merged[pool_key])
                for code, item in supplement[pool_key].items():
                    if code not in pool_merged:
                        pool_merged[code] = item
                    elif isinstance(pool_merged[code], dict) and isinstance(item, dict):
                        entry = dict(pool_merged[code])
                        for f, val in item.items():
                            if entry.get(f) is None and val is not None:
                                entry[f] = val
                        pool_merged[code] = entry
                merged[pool_key] = pool_merged
        merged["warnings"] = list(
            dict.fromkeys(
                list(merged.get("warnings") or [])
                + list(supplement.get("warnings") or [])
                + warnings_extra
            )
        )
        return merged

    def repair_archive(
        self,
        day: str,
        report=None,
        *,
        snapshot_override: dict | None = None,
        allow_network_missing: bool = False,
    ) -> dict:
        """Repair missing or partial archive for `day` by merging onto existing archive version."""
        existing = self.archive.read_meta(day, "close")
        if existing and existing.get("status") == "complete":
            return {"status": "complete", "version": existing.get("version"), "repaired": False}

        base_archive = self.archive.snapshot_from_archive(day, "close")
        local_snap = self._snapshot_from_local(day) if self.path(day).exists() else None
        repair_now = datetime.now(SHANGHAI).isoformat(timespec="seconds")
        if snapshot_override is not None:
            if base_archive is not None:
                snapshot = self._merge_snapshots(
                    base_archive, snapshot_override, fallback_time=repair_now
                )
            else:
                snapshot = dict(snapshot_override)
                supp_fetched, supp_avail, warnings_extra = self._resolve_supplement_timestamps(
                    snapshot, fallback_time=repair_now
                )
                snapshot["fetched_at"] = supp_fetched
                snapshot["available_at"] = supp_avail
                snapshot["warnings"] = list(
                    dict.fromkeys(list(snapshot.get("warnings") or []) + warnings_extra)
                )
        elif base_archive is not None:
            snapshot = (
                self._merge_snapshots(base_archive, local_snap) if local_snap else base_archive
            )
        elif local_snap is not None:
            snapshot = local_snap
        else:
            raise ValueError(f"{day} 既无主快照也无补采数据，无法修复归档")

        if (
            allow_network_missing
            and snapshot.get("date") == datetime.now(SHANGHAI).date().isoformat()
        ):
            feed = HeatFeed()
            for key, label, fn in (
                ("up", "涨停池", lambda: feed.zt_detail()),
                ("down", "跌停池", lambda: feed.dt_detail()),
                ("zb", "炸板池", lambda: feed.zb_pool()),
                ("yesterday_zt", "昨日涨停池", lambda: feed.yesterday_zt_pool()),
            ):
                if snapshot.get(key) is not None:
                    continue
                if report:
                    report(f"补采缺失{label}")
                try:
                    val = fn()
                    if key == "up":
                        snapshot["up"], snapshot["up_meta"] = val
                    elif key == "down":
                        snapshot["down"], snapshot["dt_meta"] = val
                    else:
                        snapshot[key] = val
                except FEED_ERRORS as exc:
                    snapshot.setdefault("warnings", []).append(f"补采{label}失败（{_reason(exc)}）")
            snapshot["fetched_at"] = datetime.now(SHANGHAI).isoformat(timespec="seconds")
            snapshot["available_at"] = snapshot["fetched_at"]

        try:
            meta = self.archive.save_close(snapshot)
            self.last_archive_result = {
                "date": day,
                "status": meta["status"],
                "version": meta["version"],
                "error": None,
                "missing_fields": meta.get("missing_fields") or [],
                "required_missing": meta.get("required_missing") or [],
                "conflict_count": meta.get("conflict_count", 0),
                "repaired": True,
            }
            return self.last_archive_result
        except Exception as exc:
            self.archive.record_failure(day, str(exc), channel="close", stage="repair")
            self.last_archive_result = {
                "date": day,
                "status": "failed",
                "version": None,
                "error": str(exc),
                "repaired": False,
            }
            return self.last_archive_result

    def refresh(self, report):
        with self.lock.hold(timeout_seconds=0):
            feed = HeatFeed()
            if feed.day not in self.dates():
                snapshot = feed.fetch(report, extra_board_picker=pick_extra_concepts)
                report("计算得分并校验快照")
                if datetime.now(SHANGHAI).date().isoformat() != feed.day:
                    raise ValueError("采集跨日，请在收盘后重试。")
                self.save(snapshot)
            else:
                # Even when main snapshot already exists, repair missing or partial archive!
                arch_meta = self.archive.read_meta(feed.day, "close")
                if not arch_meta or arch_meta.get("status") != "complete":
                    report("检测到归档缺失或不完整，尝试修复当日归档")
                    self.repair_archive(feed.day, report, allow_network_missing=True)
                else:
                    self.last_archive_result = {
                        "date": feed.day,
                        "status": arch_meta["status"],
                        "version": arch_meta["version"],
                        "error": None,
                        "repaired": False,
                    }
            try:
                self.attention.refresh(self, feed.day, report)
            except Exception:
                logging.getLogger(__name__).exception("Market attention update failed")
                report("热情度更新失败，收盘快照已保留")
            return feed.day

    def path(self, day):
        return self.root / (date.fromisoformat(day).isoformat() + ".parquet")

    def save(self, snapshot):
        day = snapshot["date"]
        dates = self.dates()
        if dates and day <= dates[-1]:
            raise ValueError("只允许追加新交易日")
        past = []
        for d in dates[-20:]:
            prior = pq.read_table(
                self.path(d), columns=["key", "amount", "excess"], use_threads=False
            )
            past.append({r["key"]: r for r in prior.to_pylist()})
        result = compute(snapshot, past)
        observed = snapshot.get("fetched_at") or datetime.now(SHANGHAI).isoformat(
            timespec="seconds"
        )
        metadata = dict(
            date=day,
            source=snapshot.get("source", "东方财富"),
            observed=observed,
            count=snapshot["count"],
            warnings=snapshot["warnings"],
            benchmark=snapshot["benchmark"],
        )
        records = []
        for row in result.values():
            records.append(
                {
                    **{k: row[k] for k in SUMMARY},
                    "day": day,
                    "payload": json.dumps(row, ensure_ascii=False, allow_nan=False),
                }
            )
        records.sort(key=lambda r: r["key"])
        _atomic_write(self.root, self.path(day), records, b"heat", metadata)
        detail_keys = {k for k, v in result.items() if v["kind"] in ("concept", "industry")}
        self.boards.save(snapshot, detail_keys=detail_keys)
        self.sentiment.save(snapshot)
        try:
            meta = self.archive.save_close(snapshot, fetched_at=observed)
            self.last_archive_result = {
                "date": day,
                "status": meta["status"],
                "version": meta["version"],
                "error": None,
                "missing_fields": meta.get("missing_fields") or [],
                "conflict_count": meta.get("conflict_count", 0),
                "repaired": False,
            }
        except Exception as exc:
            logging.getLogger(__name__).exception("Heat archive write failed for %s", day)
            self.archive.record_failure(day, str(exc), channel="close", stage="save")
            self.last_archive_result = {
                "date": day,
                "status": "failed",
                "version": None,
                "error": str(exc),
                "repaired": False,
            }
        return self.last_archive_result

    def rows(self, day):
        path = self.path(day)
        meta = json.loads(pq.read_metadata(path).metadata[b"heat"])
        rows = pq.read_table(path, columns=list(SUMMARY), use_threads=False).to_pylist()
        return meta, rows

    def detail(self, key, dates):
        with duckdb.connect(config={"threads": 1, "memory_limit": "96MB"}) as con:
            result = con.execute(
                "SELECT day, payload FROM read_parquet(?) WHERE key=? ORDER BY day",
                [[str(self.path(d)) for d in dates], key],
            ).fetchall()
        return {d: json.loads(payload) for d, payload in result}
