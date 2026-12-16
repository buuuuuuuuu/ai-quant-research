"""Versioned daily display snapshots. Atomic Parquet publication outside the research catalog."""

import json
from datetime import date, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from ai_quant_assistant.providers.market_heat import SHANGHAI, HeatFeed
from ai_quant_assistant.research.market_heat import compute
from ai_quant_assistant.storage.locks import InterProcessFileLock

SUMMARY = ("key", "kind", "name", "score", "weight", "amount", "change", "excess", "up", "count")


class HeatStore:
    def __init__(self, cache):
        self.root = cache / "market-heat-v1"
        self.lock = InterProcessFileLock(self.root / ".update", description="市场热度正在更新")

    def dates(self):
        return sorted(p.stem for p in self.root.glob("????-??-??.parquet"))

    def refresh(self, report):
        with self.lock.hold(timeout_seconds=0):
            feed = HeatFeed()
            if feed.day in self.dates():
                return feed.day
            snapshot = feed.fetch(report)
            report("计算得分并校验快照")
            if datetime.now(SHANGHAI).date().isoformat() != feed.day:
                raise ValueError("采集跨日，请在收盘后重试。")
            self.save(snapshot)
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
        metadata = dict(
            date=day,
            source=snapshot.get("source", "东方财富"),
            observed=datetime.now(SHANGHAI).isoformat(timespec="seconds"),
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
        table = pa.Table.from_pylist(records).replace_schema_metadata(
            {b"heat": json.dumps(metadata).encode()}
        )
        self.root.mkdir(exist_ok=True, parents=True)
        with NamedTemporaryFile(dir=self.root, delete=False) as temp:
            tmp = Path(temp.name)
        try:
            pq.write_table(table, tmp, compression="zstd", row_group_size=256)
            if pq.read_metadata(tmp).num_rows != len(records):
                raise ValueError("快照校验失败")
            tmp.replace(self.path(day))
        finally:
            tmp.unlink(missing_ok=True)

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
