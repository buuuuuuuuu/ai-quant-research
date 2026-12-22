"""Versioned, append-only Parquet archive for market heat recovery and Phase 07-09 inputs.

Stored outside DuckDB and ordinary temp caches under `cache/market-archive-v1/`.
Each day and channel stores immutable versioned Parquet files (`v1.parquet`, `v2.parquet`, ...).
"""

from __future__ import annotations

import hashlib
import json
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
        ("fetched_at", pa.string()),
        ("available_at", pa.string()),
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


class HeatArchiveStore:
    """Append-only versioned archive by (channel, day, version)."""

    def __init__(self, cache: Path):
        self.cache = Path(cache)
        self.root = self.cache / "market-archive-v1"
        self.lock = InterProcessFileLock(self.root / ".archive.lock", description="归档写入进行中")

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
        return pq.read_table(target, columns=columns, use_threads=False).to_pylist()

    def _build_records(self, snapshot: dict, *, channel: str, version: str, fetched_at: str):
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
        for code in all_codes:
            s = stocks.get(code)
            um = up_meta.get(code)
            zm = zb.get(code)
            dm = dt_meta.get(code)
            ym = yzt.get(code)
            if um is not None:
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
                trade_status = s.get("trade_status", "trading")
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
                    "fetched_at": fetched_at,
                    "available_at": f"{day}T15:00:00+08:00" if channel == "close" else fetched_at,
                }
            )
        return records

    def save_snapshot(
        self,
        snapshot: dict,
        *,
        channel: str = "close",
        allow_revision: bool = False,
        fetched_at: str | None = None,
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
            stamp = fetched_at or datetime.now(SHANGHAI).isoformat(timespec="seconds")
            records = self._build_records(
                snapshot, channel=channel, version=version, fetched_at=stamp
            )

            missing_fields = []
            if snapshot.get("up") is None:
                missing_fields.append("涨停池")
            if snapshot.get("down") is None:
                missing_fields.append("跌停池")
            if snapshot.get("zb") is None:
                missing_fields.append("炸板池")
            if snapshot.get("yesterday_zt") is None:
                missing_fields.append("昨日涨停池")
            if snapshot.get("stocks") is None or not snapshot.get("stocks"):
                missing_fields.append("全市场行情")
            if not any(r.get("reason") for r in records):
                missing_fields.append("涨停原因文本（暂无可靠源）")

            # Reason text is optional (no reliable free source yet), so it does not fail core completeness.
            required_missing = [f for f in missing_fields if not f.startswith("涨停原因")]
            status = "complete" if not required_missing else "partial"
            meta = dict(
                date=day,
                channel=channel,
                version=version,
                archive_schema=ARCHIVE_VERSION,
                status=status,
                source=snapshot.get("source", "东方财富"),
                observed=stamp,
                available_at=f"{day}T15:00:00+08:00" if channel == "close" else stamp,
                row_count=len(records),
                benchmark=snapshot.get("benchmark"),
                missing_fields=missing_fields,
                required_missing=required_missing,
                warnings=list(snapshot.get("warnings") or []),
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

    def save_close(self, snapshot: dict) -> dict:
        return self.save_snapshot(snapshot, channel="close", allow_revision=False)

    def archive_manifest(self) -> dict:
        """Build a read-only checksum manifest covering all heat archive directories."""
        files = []
        total_bytes = 0
        for name in ARCHIVE_DIRS:
            root = self.cache / name
            if not root.exists():
                continue
            for path in sorted(root.rglob("*.parquet")):
                rel = str(path.relative_to(self.cache))
                size = path.stat().st_size
                rows = pq.read_metadata(path).num_rows
                files.append(
                    dict(
                        path=rel,
                        dataset=name,
                        rows=rows,
                        size_bytes=size,
                        sha256=sha256_file(path),
                    )
                )
                total_bytes += size
        return dict(
            generated_at=datetime.now(SHANGHAI).isoformat(timespec="seconds"),
            version=ARCHIVE_VERSION,
            file_count=len(files),
            total_bytes=total_bytes,
            files=files,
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
        )

    def restore_drill(self, target_dir: Path | None = None) -> dict:
        """Copy archive directories into an isolated folder and compare row counts & SHA-256."""
        source_manifest = self.archive_manifest()
        if target_dir is None:
            with TemporaryDirectory(prefix="heat-archive-drill-") as temp_root:
                return self._verify_copy(source_manifest, Path(temp_root))
        return self._verify_copy(source_manifest, Path(target_dir))

    def _verify_copy(self, source_manifest: dict, dest: Path) -> dict:
        dest.mkdir(parents=True, exist_ok=True)
        mismatches = []
        verified = 0
        for item in source_manifest["files"]:
            src = self.cache / item["path"]
            dst = dest / item["path"]
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            dst_rows = pq.read_metadata(dst).num_rows
            dst_hash = sha256_file(dst)
            if dst_rows != item["rows"] or dst_hash != item["sha256"]:
                mismatches.append(item["path"])
            else:
                verified += 1
        return dict(
            status="verified" if not mismatches else "mismatch",
            checked_files=len(source_manifest["files"]),
            verified_files=verified,
            total_bytes=source_manifest["total_bytes"],
            mismatches=mismatches,
            checked_at=datetime.now(SHANGHAI).isoformat(timespec="seconds"),
            note="隔离目录恢复校验通过，未改动原归档与 DuckDB 主库。"
            if not mismatches
            else "发现校验值或行数不一致。",
        )
