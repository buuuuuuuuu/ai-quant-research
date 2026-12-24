"""Versioned, append-only Parquet archive for market heat recovery and Phase 07-09 inputs.

Stored outside DuckDB and ordinary temp caches under `cache/market-archive-v1/`.
Each day and channel stores immutable versioned Parquet files (`v1.parquet`, `v2.parquet`, ...).
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
from datetime import date, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

import pyarrow as pa
import pyarrow.parquet as pq

from ai_quant_assistant.providers.market_heat import SHANGHAI
from ai_quant_assistant.research.heat_quality import ARCHIVE_VERSION
from ai_quant_assistant.storage.locks import InterProcessFileLock

ARCHIVE_STOCK_SCHEMA = pa.schema(
    [
        ("day", pa.string()),
        ("code", pa.string()),
        ("name", pa.string()),
        ("industry", pa.string()),
        ("price", pa.float64()),
        ("change", pa.float64()),
        ("amount", pa.float64()),
        ("float_cap", pa.float64()),
        ("turnover", pa.float64()),
        ("trade_status", pa.string()),
        ("is_st", pa.bool_()),
        ("in_universe", pa.bool_()),
        ("limit_status", pa.string()),
        ("pool_memberships", pa.string()),
        ("conflict_flags", pa.string()),
        ("lbc", pa.int64()),
        ("fbt", pa.string()),
        ("lbt", pa.string()),
        ("open_count", pa.int64()),
        ("seal_amount", pa.float64()),
        ("seal_unit", pa.string()),
        ("days_down", pa.int64()),
        ("yzt_flag", pa.bool_()),
        ("yzt_lbc", pa.int64()),
        ("yzt_fbt", pa.string()),
        ("yzt_change", pa.float64()),
        ("reason", pa.string()),
        ("reason_source", pa.string()),
        ("source", pa.string()),
        ("channel", pa.string()),
        ("version", pa.string()),
        ("market_time", pa.string()),
        ("fetched_at", pa.string()),
        ("available_at", pa.string()),
        ("published_at", pa.string()),
    ]
)

ARCHIVE_DIRS = (
    "market-heat-v1",
    "market-boards-v1",
    "market-sentiment-v1",
    "market-attention-v1",
    "market-opinion-v1",
    "market-opinion-live-v1",
    "market-archive-v1",
)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _parse_iso(stamp: str | None) -> datetime | None:
    if not stamp:
        return None
    try:
        dt = datetime.fromisoformat(stamp)
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=SHANGHAI)
    except ValueError:
        return None


def resolve_timestamps(
    snapshot: dict,
    *,
    fetched_at: str | None = None,
    published_at: str | None = None,
) -> dict[str, str | None]:
    """Distinguish market_time, fetched_at, available_at, and published_at.

    Never hardcodes 15:00 as available_at so post-close fetches cannot masquerade as earlier-available data.
    """
    fetched = (
        fetched_at
        or snapshot.get("fetched_at")
        or datetime.now(SHANGHAI).isoformat(timespec="seconds")
    )
    published = published_at or datetime.now(SHANGHAI).isoformat(timespec="seconds")
    market_time = snapshot.get("market_time")
    if market_time is None:
        stocks = snapshot.get("stocks") or {}
        qtimes = [
            s.get("quote_time")
            for s in stocks.values()
            if isinstance(s, dict) and s.get("quote_time")
        ]
        if qtimes:
            market_time = max(qtimes)

    raw_available = snapshot.get("available_at")
    dt_fetched = _parse_iso(fetched)
    dt_avail = _parse_iso(raw_available)
    dt_market = _parse_iso(market_time)
    if dt_avail is not None and dt_fetched is not None:
        # Data cannot be available before it was actually fetched.
        effective_avail = dt_avail if dt_avail >= dt_fetched else dt_fetched
        if dt_market is not None and effective_avail < dt_market:
            effective_avail = dt_market
        available_at = effective_avail.isoformat(timespec="seconds")
    elif dt_fetched is not None and dt_market is not None:
        available_at = max(dt_fetched, dt_market).isoformat(timespec="seconds")
    else:
        available_at = fetched
    return dict(
        market_time=market_time,
        fetched_at=fetched,
        available_at=available_at,
        published_at=published,
    )


class HeatArchiveStore:
    """Append-only versioned archive by (channel, day, version)."""

    def __init__(self, cache: Path):
        self.cache = Path(cache)
        self.root = self.cache / "market-archive-v1"
        self.lock = InterProcessFileLock(self.root / ".archive.lock", description="归档写入进行中")
        self.failures_path = self.root / "failures.jsonl"

    def _day_dir(self, day: str, channel: str = "close") -> Path:
        if channel not in ("close", "backfill"):
            raise ValueError("未知归档渠道")
        clean = date.fromisoformat(day).isoformat()
        return self.root / channel / clean

    def versions(self, day: str, channel: str = "close") -> list[Path]:
        d = self._day_dir(day, channel)
        if not d.exists():
            return []
        found = []
        for path in d.glob("v*.parquet"):
            suffix = path.stem[1:]
            if suffix.isdigit():
                found.append((int(suffix), path))
        return [p for _, p in sorted(found)]

    def dates(self, channel: str = "close") -> list[str]:
        base = self.root / channel
        if not base.exists():
            return []
        days = []
        for p in base.iterdir():
            if p.is_dir() and len(p.name) == 10 and self.versions(p.name, channel):
                try:
                    date.fromisoformat(p.name)
                except ValueError:
                    continue
                days.append(p.name)
        return sorted(days)

    def latest_path(self, day: str, channel: str = "close") -> Path | None:
        vers = self.versions(day, channel)
        return vers[-1] if vers else None

    def read_meta(self, day: str, channel: str = "close", path: Path | None = None) -> dict | None:
        target = path or self.latest_path(day, channel)
        if not target or not target.exists():
            return None
        raw = pq.read_metadata(target).metadata or {}
        if b"archive" not in raw:
            return None
        return json.loads(raw[b"archive"])

    def read_rows(
        self,
        day: str,
        *,
        channel: str = "close",
        columns: list[str] | None = None,
        path: Path | None = None,
    ) -> list[dict]:
        target = path or self.latest_path(day, channel)
        if not target or not target.exists():
            return []
        if columns is None:
            return pq.read_table(target, use_threads=False).to_pylist()
        schema_names = set(pq.read_schema(target).names)
        present = [c for c in columns if c in schema_names]
        rows = (
            pq.read_table(target, columns=present, use_threads=False).to_pylist() if present else []
        )
        missing = [c for c in columns if c not in schema_names]
        if missing:
            for r in rows:
                for col in missing:
                    r[col] = None
        return rows

    def record_failure(
        self, day: str, reason: str, *, channel: str = "close", stage: str = "archive"
    ) -> dict:
        """Persist archive write failures so errors are never silently swallowed."""
        entry = dict(
            date=day,
            channel=channel,
            stage=stage,
            reason=str(reason),
            recorded_at=datetime.now(SHANGHAI).isoformat(timespec="seconds"),
        )
        self.root.mkdir(parents=True, exist_ok=True)
        with self.lock.hold(timeout_seconds=5):
            existing = []
            if self.failures_path.exists():
                existing = self.failures_path.read_text(encoding="utf-8").splitlines()[-199:]
            existing.append(json.dumps(entry, ensure_ascii=False))
            with NamedTemporaryFile(
                dir=self.root, delete=False, mode="w", encoding="utf-8", suffix=".tmp"
            ) as tmp_f:
                tmp_path = Path(tmp_f.name)
                tmp_f.write("\n".join(existing) + "\n")
            try:
                tmp_path.replace(self.failures_path)
            finally:
                tmp_path.unlink(missing_ok=True)
        return entry

    def read_failures(self, day: str | None = None) -> list[dict]:
        if not self.failures_path.exists():
            return []
        out = []
        for line in self.failures_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if day is None or item.get("date") == day:
                out.append(item)
        return out

    def _build_records(
        self,
        snapshot: dict,
        *,
        channel: str,
        version: str,
        stamps: dict[str, str | None],
    ) -> tuple[list[dict], list[dict]]:
        day = snapshot["date"]
        stocks = snapshot.get("stocks") or {}
        up = snapshot.get("up")
        up_meta = snapshot.get("up_meta") or {}
        if not up_meta and up:
            up_meta = {c: {"lbc": v} for c, v in up.items()}
        zb = snapshot.get("zb") or {}
        down = snapshot.get("down")
        dt_meta = snapshot.get("dt_meta") or {}
        if not dt_meta and down:
            dt_meta = {c: {} for c in down}
        yzt = snapshot.get("yesterday_zt") or {}
        source = snapshot.get("source", "东方财富")
        all_codes = sorted(set(stocks) | set(up_meta) | set(zb) | set(dt_meta) | set(yzt))
        records = []
        conflicts = []
        for code in all_codes:
            s = stocks.get(code)
            um = up_meta.get(code)
            zm = zb.get(code)
            dm = dt_meta.get(code)
            ym = yzt.get(code)

            memberships = []
            if um is not None:
                memberships.append("up")
            if zm is not None:
                memberships.append("zb")
            if dm is not None:
                memberships.append("down")

            flags = []
            if um is not None and zm is not None:
                flags.append("up_and_zb")
            if um is not None and dm is not None:
                flags.append("up_and_down")
            if zm is not None and dm is not None:
                flags.append("zb_and_down")

            if flags:
                # Preserve conflict evidence instead of silently overriding!
                limit_status = "conflict"
                conflicts.append(
                    dict(
                        code=code,
                        name=(s or {}).get("name") or code,
                        pools=memberships,
                        flags=flags,
                        up_lbc=um.get("lbc") if um else None,
                        zb_fbt=zm.get("fbt") if zm else None,
                        down_days=dm.get("days_down") if dm else None,
                        detail=f"同时出现在 {'/'.join(memberships)} 池",
                    )
                )
                lbc = um.get("lbc") if um else None
                fbt = (um or zm or dm or {}).get("fbt")
                lbt = (um or dm or {}).get("lbt")
                open_count = (um or zm or dm or {}).get(
                    "open_count", (um or zm or dm or {}).get("zbc")
                )
                seal_amount = (um or dm or {}).get("seal_amount")
                seal_unit = (um or dm or {}).get("seal_unit") or (
                    "元" if seal_amount is not None else None
                )
                days_down = dm.get("days_down") if dm else None
                reason = um.get("reason") if um else None
                reason_source = um.get("reason_source") if um else None
            elif um is not None:
                limit_status = "limit_up"
                lbc = um.get("lbc")
                fbt = um.get("fbt")
                lbt = um.get("lbt")
                open_count = um.get("open_count", um.get("zbc"))
                seal_amount = um.get("seal_amount")
                seal_unit = um.get("seal_unit") or ("元" if seal_amount is not None else None)
                days_down = None
                reason = um.get("reason")
                reason_source = um.get("reason_source")
            elif zm is not None:
                limit_status = "broken"
                lbc = None
                fbt = zm.get("fbt")
                lbt = None
                open_count = zm.get("open_count", zm.get("zbc"))
                seal_amount = None
                seal_unit = None
                days_down = None
                reason = None
                reason_source = None
            elif dm is not None:
                limit_status = "limit_down"
                lbc = None
                fbt = dm.get("fbt")
                lbt = dm.get("lbt")
                open_count = dm.get("open_count")
                seal_amount = dm.get("seal_amount")
                seal_unit = dm.get("seal_unit") or ("元" if seal_amount is not None else None)
                days_down = dm.get("days_down")
                reason = None
                reason_source = None
            else:
                limit_status = None
                lbc = fbt = lbt = open_count = seal_amount = seal_unit = days_down = None
                reason = reason_source = None

            if s is not None:
                price = s.get("price")
                change = s.get("change")
                amount = s.get("amount")
                float_cap = s.get("float_cap")
                turnover = s.get("turnover")
                name = s.get("name")
                industry = s.get("industry") or None
                raw_ts = s.get("trade_status")
                trade_status = str(raw_ts).strip() if raw_ts not in (None, "") else "unknown"
                is_st = bool(s.get("is_st", "ST" in str(name or "").upper()))
                in_universe = True
            else:
                pool_src = um or zm or dm or ym or {}
                price = pool_src.get("price")
                change = pool_src.get("change")
                amount = pool_src.get("amount")
                float_cap = None
                turnover = None
                name = None
                industry = pool_src.get("industry")
                trade_status = "unknown"
                is_st = None
                in_universe = False

            records.append(
                {
                    "day": day,
                    "code": code,
                    "name": name,
                    "industry": industry,
                    "price": price,
                    "change": change,
                    "amount": amount,
                    "float_cap": float_cap,
                    "turnover": turnover,
                    "trade_status": trade_status,
                    "is_st": is_st,
                    "in_universe": in_universe,
                    "limit_status": limit_status,
                    "pool_memberships": ",".join(memberships) if memberships else None,
                    "conflict_flags": json.dumps(flags, ensure_ascii=False) if flags else None,
                    "lbc": lbc,
                    "fbt": fbt,
                    "lbt": lbt,
                    "open_count": open_count,
                    "seal_amount": seal_amount,
                    "seal_unit": seal_unit,
                    "days_down": days_down,
                    "yzt_flag": bool(ym is not None),
                    "yzt_lbc": ym.get("lbc") if isinstance(ym, dict) else None,
                    "yzt_fbt": ym.get("fbt") if isinstance(ym, dict) else None,
                    "yzt_change": ym.get("change") if isinstance(ym, dict) else None,
                    "reason": reason,
                    "reason_source": reason_source,
                    "source": source,
                    "channel": channel,
                    "version": version,
                    "market_time": stamps["market_time"],
                    "fetched_at": stamps["fetched_at"],
                    "available_at": stamps["available_at"],
                    "published_at": stamps["published_at"],
                }
            )
        return records, conflicts

    def save_snapshot(
        self,
        snapshot: dict,
        *,
        channel: str = "close",
        allow_revision: bool = False,
        fetched_at: str | None = None,
        published_at: str | None = None,
    ) -> dict:
        """Write an immutable versioned snapshot. Never overwrites a complete version."""
        day = date.fromisoformat(snapshot["date"]).isoformat()
        with self.lock.hold(timeout_seconds=5):
            existing = self.versions(day, channel)
            if existing:
                latest_meta = self.read_meta(day, channel, existing[-1]) or {}
                if latest_meta.get("status") == "complete" and not allow_revision:
                    return latest_meta
            next_num = (int(existing[-1].stem[1:]) + 1) if existing else 1
            version = f"v{next_num}"
            stamps = resolve_timestamps(snapshot, fetched_at=fetched_at, published_at=published_at)
            records, conflicts = self._build_records(
                snapshot, channel=channel, version=version, stamps=stamps
            )

            missing_codes: list[str] = []
            missing_fields: list[str] = []
            if snapshot.get("up") is None:
                missing_codes.append("zt_pool")
                missing_fields.append("涨停池")
            if snapshot.get("down") is None:
                missing_codes.append("dt_pool")
                missing_fields.append("跌停池")
            if snapshot.get("zb") is None:
                missing_codes.append("zb_pool")
                missing_fields.append("炸板池")
            if snapshot.get("yesterday_zt") is None:
                missing_codes.append("yesterday_zt")
                missing_fields.append("昨日涨停池")
            if snapshot.get("stocks") is None or not snapshot.get("stocks"):
                missing_codes.append("stocks")
                missing_fields.append("全市场行情")

            # Row-level required field integrity checks (P0-4).
            bad_price = 0
            bad_change = 0
            unknown_status = 0
            for r in records:
                tstat = r.get("trade_status")
                if tstat == "unknown":
                    unknown_status += 1
                    continue
                if tstat == "trading":
                    p = r.get("price")
                    c = r.get("change")
                    if (
                        p is None
                        or not isinstance(p, (int, float))
                        or not math.isfinite(p)
                        or p <= 0
                    ):
                        bad_price += 1
                    if c is None or not isinstance(c, (int, float)) or not math.isfinite(c):
                        bad_change += 1
            if bad_price > 0:
                missing_codes.append("close_price")
                missing_fields.append(f"个股收盘价缺失或无效（{bad_price} 只）")
            if bad_change > 0:
                missing_codes.append("pct_change")
                missing_fields.append(f"个股涨跌幅缺失或无效（{bad_change} 只）")
            if unknown_status > 0:
                missing_codes.append("trade_status")
                missing_fields.append(f"交易状态未知（{unknown_status} 只）")

            required_missing_codes = list(missing_codes)
            required_missing = list(missing_fields)
            optional_missing_codes: list[str] = []
            if not any(r.get("reason") for r in records):
                missing_codes.append("reason_text")
                optional_missing_codes.append("reason_text")
                missing_fields.append("涨停原因文本（暂无可靠源）")

            warnings = list(snapshot.get("warnings") or [])
            if conflicts:
                warnings.append(f"检测到 {len(conflicts)} 只跨池冲突股票，已保留原始证据")
            status = "complete" if (not required_missing_codes and not conflicts) else "partial"
            meta = dict(
                date=day,
                channel=channel,
                version=version,
                archive_schema=ARCHIVE_VERSION,
                status=status,
                source=snapshot.get("source", "东方财富"),
                observed=stamps["fetched_at"],
                market_time=stamps["market_time"],
                fetched_at=stamps["fetched_at"],
                available_at=stamps["available_at"],
                published_at=stamps["published_at"],
                row_count=len(records),
                benchmark=snapshot.get("benchmark"),
                missing_codes=missing_codes,
                required_missing_codes=required_missing_codes,
                optional_missing_codes=optional_missing_codes,
                missing_fields=missing_fields,
                required_missing=required_missing,
                conflict_count=len(conflicts),
                conflicts=conflicts[:50],
                warnings=warnings,
                supersedes=existing[-1].stem if existing else None,
            )

            day_dir = self._day_dir(day, channel)
            day_dir.mkdir(parents=True, exist_ok=True)
            target = day_dir / f"{version}.parquet"
            table = pa.Table.from_pylist(
                records, schema=ARCHIVE_STOCK_SCHEMA
            ).replace_schema_metadata({b"archive": json.dumps(meta, ensure_ascii=False).encode()})
            with NamedTemporaryFile(dir=day_dir, delete=False, suffix=".tmp") as handle:
                tmp = Path(handle.name)
            try:
                pq.write_table(table, tmp, compression="zstd", row_group_size=512)
                written = pq.read_metadata(tmp)
                if written.num_rows != len(records):
                    raise ValueError("归档写入行数校验失败")
                meta["sha256"] = sha256_file(tmp)
                meta["size_bytes"] = tmp.stat().st_size
                tmp.replace(target)
            finally:
                tmp.unlink(missing_ok=True)
            return meta

    def save_close(self, snapshot: dict, *, fetched_at: str | None = None) -> dict:
        return self.save_snapshot(
            snapshot, channel="close", allow_revision=False, fetched_at=fetched_at
        )

    def archive_manifest(self) -> dict:
        """Build a read-only checksum manifest covering all heat archive directories."""
        files = []
        total_bytes = 0
        errors = []
        for name in ARCHIVE_DIRS:
            root = self.cache / name
            if not root.exists():
                continue
            for path in sorted(root.rglob("*.parquet")):
                rel = str(path.relative_to(self.cache))
                try:
                    size = path.stat().st_size
                    rows = pq.read_metadata(path).num_rows
                    digest = sha256_file(path)
                except Exception as exc:
                    errors.append(dict(path=rel, reason=str(exc)))
                    continue
                files.append(
                    dict(
                        path=rel,
                        dataset=name,
                        rows=rows,
                        size_bytes=size,
                        sha256=digest,
                    )
                )
                total_bytes += size
        return dict(
            generated_at=datetime.now(SHANGHAI).isoformat(timespec="seconds"),
            version=ARCHIVE_VERSION,
            file_count=len(files),
            total_bytes=total_bytes,
            files=files,
            errors=errors,
        )

    def inventory(self) -> dict:
        """Read-only inventory of local heat snapshots & archive coverage."""
        datasets = {}
        for name in ARCHIVE_DIRS:
            root = self.cache / name
            if not root.exists():
                datasets[name] = dict(exists=False, file_count=0, dates=[], total_bytes=0)
                continue
            parquets = sorted(root.rglob("*.parquet"))
            dates = sorted(
                {
                    p.parent.name if name == "market-archive-v1" else p.stem
                    for p in parquets
                    if len(p.parent.name if name == "market-archive-v1" else p.stem) == 10
                }
            )
            datasets[name] = dict(
                exists=True,
                file_count=len(parquets),
                dates=dates,
                total_bytes=sum(p.stat().st_size for p in parquets),
            )
        return dict(
            cache_dir=str(self.cache),
            generated_at=datetime.now(SHANGHAI).isoformat(timespec="seconds"),
            datasets=datasets,
            failures_count=len(self.read_failures()),
        )

    def audit_archive_completeness(
        self,
        days: list[str] | None = None,
        *,
        heat_store=None,
        calendar_known: bool = True,
    ) -> dict:
        """Audit close archive completeness across all 6 required domains over expected dates.

        When `calendar_known=False` and no explicit `days` are provided, explicitly reports
        `calendar_known=False` instead of claiming zero missing trading days. Never overwrites
        snapshots and never fabricates missing data.
        """
        from ai_quant_assistant.research.heat_quality import resolve_missing_codes

        if days is not None:
            target_days = sorted(dict.fromkeys(days))
        else:
            arch_days = set(self.dates("close"))
            legacy_days = set(heat_store.dates()) if heat_store is not None else set()
            target_days = sorted(arch_days | legacy_days)
        unrecoverable_codes = {
            "yesterday_zt",
            "close_price",
            "trade_status",
            "dt_detail",
            "zt_pool",
            "zb_pool",
        }
        items = []
        counts = dict(complete=0, partial_repairable=0, partial_unrecoverable=0, missing=0)
        for d in target_days:
            meta = self.read_meta(d, "close")
            if meta is not None:
                miss_codes = sorted(resolve_missing_codes(meta))
                req_miss = [c for c in miss_codes if c != "reason_text"]
                conflicts = int(meta.get("conflict_count") or 0)
                if not req_miss and conflicts == 0:
                    st = "complete"
                    counts["complete"] += 1
                else:
                    st = "partial_repairable"
                    counts["partial_repairable"] += 1
                items.append(
                    dict(
                        date=d,
                        archive_status=st,
                        version=meta.get("version"),
                        row_count=int(meta.get("row_count") or 0),
                        missing_codes=miss_codes,
                        required_missing_codes=req_miss,
                        conflict_count=conflicts,
                        unrecoverable_fields=[],
                        can_repair=(st != "complete"),
                    )
                )
            elif heat_store is not None and heat_store.path(d).exists():
                has_sent = heat_store.sentiment.path(d).exists()
                srow: dict = {}
                if has_sent:
                    try:
                        _, srow = heat_store.sentiment.read(d)
                    except Exception:
                        srow = {}
                unrec = ["close_price", "trade_status", "yesterday_zt"]
                if not has_sent or srow.get("up_meta") is None:
                    unrec.append("zt_pool")
                if not has_sent or srow.get("down_codes") is None:
                    unrec.append("dt_pool")
                else:
                    unrec.append("dt_detail")
                if not has_sent or srow.get("zb") is None:
                    unrec.append("zb_pool")
                counts["partial_unrecoverable"] += 1
                items.append(
                    dict(
                        date=d,
                        archive_status="partial_unrecoverable",
                        version="legacy-v1",
                        row_count=None,
                        missing_codes=sorted(set(unrec)),
                        required_missing_codes=sorted(set(unrec)),
                        conflict_count=0,
                        unrecoverable_fields=sorted(set(unrec) & unrecoverable_codes),
                        can_repair=True,
                        note="旧版快照未落盘逐股收盘价/交易状态/昨日涨停池明细，仅可生成独立新版归档记录，历史实时榜不可回补。",
                    )
                )
            else:
                counts["missing"] += 1
                items.append(
                    dict(
                        date=d,
                        archive_status="missing",
                        version=None,
                        row_count=0,
                        missing_codes=["all_required"],
                        required_missing_codes=["all_required"],
                        conflict_count=0,
                        unrecoverable_fields=["all_required"],
                        can_repair=False,
                        note="本地无该日收盘归档或旧版快照，历史实时榜不可回补。",
                    )
                )
        return dict(
            calendar_known=bool(calendar_known),
            checked_days=len(target_days),
            summary=counts,
            required_domains=[
                "stocks",
                "trade_status",
                "zt_pool",
                "dt_pool",
                "zb_pool",
                "yesterday_zt",
            ],
            note=(
                None
                if calendar_known
                else "交易日历未知或存在断链，仅核查本地已有文件，无法统计应采缺失天数。"
            ),
            days=items,
        )

    def backup_archive(self, backup_root: Path | None = None) -> dict:
        """Create a true content-addressed incremental backup of all archive directories (P1-5).

        Unchanged files (matching SHA-256 already present and valid under `backup_root/objects/`)
        are reused by reference without copying bytes again.
        """
        source_manifest = self.archive_manifest()
        if source_manifest["errors"]:
            return dict(
                status="failed",
                backup_id=None,
                backup_path=None,
                checked_files=source_manifest["file_count"],
                verified_files=0,
                copied_files=0,
                reused_files=0,
                copied_bytes=0,
                total_bytes=source_manifest["total_bytes"],
                errors=source_manifest["errors"],
                created_at=datetime.now(SHANGHAI).isoformat(timespec="seconds"),
                note="源归档存在损坏或不可读文件，已中止备份。",
            )
        if source_manifest["file_count"] == 0:
            return dict(
                status="empty",
                backup_id=None,
                backup_path=None,
                checked_files=0,
                verified_files=0,
                copied_files=0,
                reused_files=0,
                copied_bytes=0,
                total_bytes=0,
                errors=[],
                created_at=datetime.now(SHANGHAI).isoformat(timespec="seconds"),
                note="归档为空，未生成空备份。",
            )
        root = Path(backup_root) if backup_root else self.default_backup_root()
        objects_dir = root / "objects"
        objects_dir.mkdir(parents=True, exist_ok=True)
        prev_backups = self.list_backups(root)
        base_backup_id = prev_backups[0]["backup_id"] if prev_backups else None

        stamp = datetime.now(SHANGHAI).strftime("%Y%m%dT%H%M%S")
        backup_id = f"heat-archive-{stamp}"
        staging = root / f".{backup_id}.staging"
        final_dir = root / backup_id
        if staging.exists():
            shutil.rmtree(staging)
        staging.mkdir(parents=True, exist_ok=True)
        try:
            copied_files = 0
            reused_files = 0
            copied_bytes = 0
            verified = 0
            mismatches: list[str] = []
            errors: list[dict] = []
            manifest_files: list[dict] = []

            for item in source_manifest["files"]:
                rel = item["path"]
                digest = item["sha256"]
                src = self.cache / rel
                obj = objects_dir / digest
                entry = dict(item)
                try:
                    if not src.is_file():
                        raise FileNotFoundError("源文件缺失")
                    if obj.is_file() and sha256_file(obj) == digest:
                        entry["storage"] = "reused"
                        reused_files += 1
                    else:
                        tmp_obj = objects_dir / f".{digest}.{os.getpid()}.tmp"
                        shutil.copy2(src, tmp_obj)
                        dst_rows = pq.read_metadata(tmp_obj).num_rows
                        dst_hash = sha256_file(tmp_obj)
                        if dst_rows != item["rows"] or dst_hash != digest:
                            tmp_obj.unlink(missing_ok=True)
                            mismatches.append(rel)
                            manifest_files.append(entry)
                            continue
                        tmp_obj.replace(obj)
                        entry["storage"] = "copied"
                        copied_files += 1
                        copied_bytes += int(item.get("bytes") or obj.stat().st_size)
                    verified += 1
                    manifest_files.append(entry)
                except Exception as exc:
                    mismatches.append(rel)
                    errors.append(dict(path=rel, reason=str(exc)))
                    manifest_files.append(entry)

            if mismatches or errors:
                shutil.rmtree(staging, ignore_errors=True)
                return dict(
                    status="failed",
                    backup_id=backup_id,
                    backup_path=None,
                    base_backup_id=base_backup_id,
                    checked_files=len(source_manifest["files"]),
                    verified_files=verified,
                    copied_files=copied_files,
                    reused_files=reused_files,
                    copied_bytes=copied_bytes,
                    total_bytes=source_manifest["total_bytes"],
                    mismatches=mismatches,
                    errors=errors,
                    created_at=datetime.now(SHANGHAI).isoformat(timespec="seconds"),
                    note="增量备份校验未通过，已清理临时目录。",
                )

            manifest = dict(
                source_manifest,
                backup_mode="incremental",
                base_backup_id=base_backup_id,
                copied_files=copied_files,
                reused_files=reused_files,
                copied_bytes=copied_bytes,
                files=manifest_files,
            )
            (staging / "manifest.json").write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            if final_dir.exists():
                backup_id = f"{backup_id}-{datetime.now(SHANGHAI).strftime('%f')}"
                final_dir = root / backup_id
            staging.replace(final_dir)
            return dict(
                status="verified",
                backup_id=backup_id,
                backup_path=str(final_dir),
                backup_mode="incremental",
                base_backup_id=base_backup_id,
                checked_files=len(manifest_files),
                verified_files=verified,
                copied_files=copied_files,
                reused_files=reused_files,
                copied_bytes=copied_bytes,
                total_bytes=source_manifest["total_bytes"],
                mismatches=[],
                created_at=datetime.now(SHANGHAI).isoformat(timespec="seconds"),
                note=(
                    f"增量备份已完成：新增复制 {copied_files} 个（{copied_bytes / 1024:.1f} KB），"
                    f"复用历史未变更 {reused_files} 个文件。"
                ),
            )
        except Exception as exc:
            shutil.rmtree(staging, ignore_errors=True)
            return dict(
                status="failed",
                backup_id=backup_id,
                backup_path=None,
                checked_files=source_manifest["file_count"],
                verified_files=0,
                copied_files=0,
                reused_files=0,
                copied_bytes=0,
                total_bytes=source_manifest["total_bytes"],
                errors=[str(exc)],
                created_at=datetime.now(SHANGHAI).isoformat(timespec="seconds"),
                note=f"归档备份失败：{exc}",
            )

    def snapshot_from_archive(self, day: str, channel: str = "close") -> dict | None:
        """Reconstruct a lossless snapshot dict from the latest persisted archive version."""
        path = self.latest_path(day, channel)
        if not path or not path.exists():
            return None
        meta = self.read_meta(day, channel, path) or {}
        rows = self.read_rows(day, channel=channel, path=path)
        req_missing = set(meta.get("required_missing") or ())
        stocks: dict[str, dict] = {}
        up: dict[str, int] = {}
        up_meta: dict[str, dict] = {}
        zb: dict[str, dict] = {}
        down: dict[str, int] = {}
        dt_meta: dict[str, dict] = {}
        yzt: dict[str, dict] = {}
        for r in rows:
            code = r["code"]
            if r.get("in_universe"):
                stocks[code] = dict(
                    name=r.get("name"),
                    industry=r.get("industry"),
                    price=r.get("price"),
                    change=r.get("change"),
                    amount=r.get("amount"),
                    float_cap=r.get("float_cap"),
                    turnover=r.get("turnover"),
                    trade_status=r.get("trade_status") or "unknown",
                    is_st=r.get("is_st"),
                )
            pools = set((r.get("pool_memberships") or "").split(",")) - {""}
            ls = r.get("limit_status")
            if ls == "limit_up" or "up" in pools:
                if r.get("lbc") is not None:
                    up[code] = int(r["lbc"])
                up_meta[code] = dict(
                    lbc=r.get("lbc"),
                    fbt=r.get("fbt"),
                    lbt=r.get("lbt"),
                    zbc=r.get("open_count"),
                    open_count=r.get("open_count"),
                    seal_amount=r.get("seal_amount"),
                    seal_unit=r.get("seal_unit"),
                    amount=r.get("amount"),
                    price=r.get("price"),
                    change=r.get("change"),
                    industry=r.get("industry"),
                    reason=r.get("reason"),
                    reason_source=r.get("reason_source"),
                )
            if ls == "broken" or "zb" in pools:
                zb[code] = dict(
                    fbt=r.get("fbt"),
                    zbc=r.get("open_count"),
                    open_count=r.get("open_count"),
                    amount=r.get("amount"),
                    price=r.get("price"),
                    change=r.get("change"),
                    industry=r.get("industry"),
                )
            if ls == "limit_down" or "down" in pools:
                down[code] = 1
                dt_meta[code] = dict(
                    fbt=r.get("fbt"),
                    lbt=r.get("lbt"),
                    open_count=r.get("open_count"),
                    seal_amount=r.get("seal_amount"),
                    seal_unit=r.get("seal_unit"),
                    amount=r.get("amount"),
                    price=r.get("price"),
                    change=r.get("change"),
                    industry=r.get("industry"),
                    days_down=r.get("days_down"),
                )
            if r.get("yzt_flag"):
                yzt[code] = dict(
                    lbc=r.get("yzt_lbc"),
                    fbt=r.get("yzt_fbt"),
                    change=r.get("yzt_change"),
                )
        return dict(
            date=day,
            source=meta.get("source") or "东方财富",
            benchmark=meta.get("benchmark"),
            stocks=None if "全市场行情" in req_missing else stocks,
            up=None if "涨停池" in req_missing else up,
            up_meta=None if "涨停池" in req_missing else up_meta,
            down=None if "跌停池" in req_missing else down,
            dt_meta=None if "跌停池" in req_missing else dt_meta,
            zb=None if "炸板池" in req_missing else zb,
            yesterday_zt=None if "昨日涨停池" in req_missing else yzt,
            market_time=meta.get("market_time"),
            fetched_at=meta.get("fetched_at") or meta.get("observed"),
            available_at=meta.get("available_at"),
            warnings=list(meta.get("warnings") or []),
        )

    def default_backup_root(self) -> Path:
        return self.cache.parent / "heat-archive-backups"

    def list_backups(self, backup_root: Path | None = None) -> list[dict]:
        """List persisted archive backups sorted newest-first."""
        root = Path(backup_root) if backup_root else self.default_backup_root()
        if not root.exists():
            return []
        found = []
        for d in sorted(root.iterdir(), reverse=True):
            if not d.is_dir() or d.name.startswith(".") or d.name == "objects":
                continue
            manifest_path = d / "manifest.json"
            if not manifest_path.is_file():
                continue
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                found.append(
                    dict(
                        backup_id=d.name,
                        path=str(d),
                        backup_mode=manifest.get("backup_mode", "full"),
                        base_backup_id=manifest.get("base_backup_id"),
                        copied_files=manifest.get("copied_files"),
                        reused_files=manifest.get("reused_files"),
                        copied_bytes=manifest.get("copied_bytes"),
                        generated_at=manifest.get("generated_at"),
                        file_count=manifest.get("file_count", 0),
                        total_bytes=manifest.get("total_bytes", 0),
                    )
                )
            except Exception as exc:
                found.append(
                    dict(
                        backup_id=d.name,
                        path=str(d),
                        generated_at=None,
                        file_count=0,
                        total_bytes=0,
                        error=str(exc),
                    )
                )
        return found

    def restore_from_backup(
        self,
        backup_id: str | None = None,
        *,
        backup_root: Path | None = None,
        target_dir: Path | None = None,
    ) -> dict:
        """Restore and checksum-verify strictly from a persisted backup directory (P1-3)."""
        root = Path(backup_root) if backup_root else self.default_backup_root()
        if backup_id:
            if "/" in backup_id or "\\" in backup_id or backup_id.startswith("."):
                return dict(
                    status="failed",
                    backup_id=backup_id,
                    checked_files=0,
                    verified_files=0,
                    total_bytes=0,
                    mismatches=[],
                    errors=[{"path": backup_id, "reason": "非法备份编号"}],
                    checked_at=datetime.now(SHANGHAI).isoformat(timespec="seconds"),
                    note="非法备份编号。",
                )
            backup_dir = root / backup_id
        else:
            backups = self.list_backups(root)
            if not backups:
                return dict(
                    status="empty",
                    backup_id=None,
                    checked_files=0,
                    verified_files=0,
                    total_bytes=0,
                    mismatches=[],
                    errors=[],
                    checked_at=datetime.now(SHANGHAI).isoformat(timespec="seconds"),
                    note="未找到任何持久化备份，请先创建备份再执行恢复演练。",
                )
            backup_id = backups[0]["backup_id"]
            backup_dir = root / backup_id

        manifest_path = backup_dir / "manifest.json"
        if not manifest_path.is_file():
            return dict(
                status="failed",
                backup_id=backup_id,
                checked_files=0,
                verified_files=0,
                total_bytes=0,
                mismatches=["manifest.json"],
                errors=[{"path": "manifest.json", "reason": "备份清单缺失"}],
                checked_at=datetime.now(SHANGHAI).isoformat(timespec="seconds"),
                note="持久化备份缺少 manifest.json，恢复校验失败。",
            )
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception as exc:
            return dict(
                status="failed",
                backup_id=backup_id,
                checked_files=0,
                verified_files=0,
                total_bytes=0,
                mismatches=["manifest.json"],
                errors=[{"path": "manifest.json", "reason": f"清单解析失败：{exc}"}],
                checked_at=datetime.now(SHANGHAI).isoformat(timespec="seconds"),
                note="备份清单损坏，恢复校验失败。",
            )

        files = manifest.get("files") or []
        if not files:
            return dict(
                status="empty",
                backup_id=backup_id,
                checked_files=0,
                verified_files=0,
                total_bytes=0,
                mismatches=[],
                errors=[],
                checked_at=datetime.now(SHANGHAI).isoformat(timespec="seconds"),
                note="备份清单为空，未返回 verified。",
            )

        def _run(dest: Path) -> dict:
            res = self._verify_copy_from(
                backup_dir,
                manifest,
                dest,
                objects_dir=(root / "objects")
                if manifest.get("backup_mode") == "incremental"
                else None,
            )
            res["backup_id"] = backup_id
            res["source_kind"] = "persisted_backup"
            res["backup_mode"] = manifest.get("backup_mode", "full")
            res["copied_files"] = manifest.get("copied_files")
            res["reused_files"] = manifest.get("reused_files")
            if res["status"] == "verified":
                res["note"] = f"已从持久化备份 {backup_id} 隔离恢复并完成行数与 SHA-256 校验。"
            else:
                res["status"] = "failed"
                res["note"] = f"持久化备份 {backup_id} 存在损坏、缺失或校验不一致，恢复演练失败。"
            return res

        if target_dir is None:
            with TemporaryDirectory(prefix="heat-backup-restore-") as temp_root:
                return _run(Path(temp_root))
        return _run(Path(target_dir))

    def restore_drill(
        self,
        target_dir: Path | None = None,
        *,
        backup_id: str | None = None,
        backup_root: Path | None = None,
    ) -> dict:
        """Restore drill: verify strictly from persisted backup when available; never fake empty."""
        root = Path(backup_root) if backup_root else self.default_backup_root()
        if backup_id or self.list_backups(root):
            return self.restore_from_backup(backup_id, backup_root=root, target_dir=target_dir)
        # Fallback when no persisted backup exists yet: report empty or verify live archive explicitly.
        source_manifest = self.archive_manifest()
        if source_manifest["errors"]:
            return dict(
                status="failed",
                checked_files=source_manifest["file_count"],
                verified_files=0,
                total_bytes=source_manifest["total_bytes"],
                mismatches=[e["path"] for e in source_manifest["errors"]],
                errors=source_manifest["errors"],
                checked_at=datetime.now(SHANGHAI).isoformat(timespec="seconds"),
                note="源归档存在损坏或不可读文件，恢复校验失败。",
            )
        if source_manifest["file_count"] == 0:
            return dict(
                status="empty",
                checked_files=0,
                verified_files=0,
                total_bytes=0,
                mismatches=[],
                errors=[],
                checked_at=datetime.now(SHANGHAI).isoformat(timespec="seconds"),
                note="归档与备份均为空，暂无可校验文件；未返回 verified。",
            )
        return dict(
            status="empty",
            source_kind="no_backup",
            checked_files=0,
            verified_files=0,
            total_bytes=source_manifest["total_bytes"],
            mismatches=[],
            errors=[],
            checked_at=datetime.now(SHANGHAI).isoformat(timespec="seconds"),
            note="尚未创建持久化备份，无法执行备份恢复演练；请先点击「创建备份」。",
        )

    def _verify_copy(self, source_manifest: dict, dest: Path) -> dict:
        return self._verify_copy_from(self.cache, source_manifest, dest)

    def _verify_copy_from(
        self,
        src_root: Path,
        source_manifest: dict,
        dest: Path,
        *,
        objects_dir: Path | None = None,
    ) -> dict:
        dest.mkdir(parents=True, exist_ok=True)
        mismatches = []
        errors = []
        verified = 0
        for item in source_manifest["files"]:
            if objects_dir is not None:
                src = objects_dir / item["sha256"]
            else:
                src = src_root / item["path"]
            dst = dest / item["path"]
            try:
                if not src.is_file():
                    raise FileNotFoundError("文件缺失")
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                dst_rows = pq.read_metadata(dst).num_rows
                dst_hash = sha256_file(dst)
                if dst_rows != item["rows"] or dst_hash != item["sha256"]:
                    mismatches.append(item["path"])
                else:
                    verified += 1
            except Exception as exc:
                mismatches.append(item["path"])
                errors.append(dict(path=item["path"], reason=str(exc)))
        ok = (not mismatches) and (not errors) and source_manifest["file_count"] > 0
        return dict(
            status="verified" if ok else "mismatch",
            checked_files=len(source_manifest["files"]),
            verified_files=verified,
            total_bytes=source_manifest["total_bytes"],
            mismatches=mismatches,
            errors=errors,
            checked_at=datetime.now(SHANGHAI).isoformat(timespec="seconds"),
            note="隔离目录恢复校验通过，未改动原归档与 DuckDB 主库。"
            if ok
            else "发现校验值或行数不一致，或复制失败。",
        )
