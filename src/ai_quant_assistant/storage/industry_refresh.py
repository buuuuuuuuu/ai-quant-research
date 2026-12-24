"""Daily observed industry snapshot writer reusing Schema v23 `security_industry_history`.

Strictly records `history_mode='observed_snapshot'` with `effective_from = as_of`,
`published_at = fetched_at`, and `knowledge_time = fetched_at`. NEVER backdates current
industry labels to fabricate historical point-in-time membership.
"""

from __future__ import annotations

import hashlib
from datetime import date, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from ai_quant_assistant.providers.industry_classification import FreeIndustryProvider
from ai_quant_assistant.providers.market_heat import SHANGHAI
from ai_quant_assistant.storage.database import LocalDatabase

CLASSIFICATION_SYSTEM = "eastmoney_industry"


def _record_id(security_id: str, system: str, effective_from: date, industry_name: str) -> str:
    raw = f"{security_id}|{system}|{effective_from.isoformat()}|{industry_name}"
    return "ind-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


class IndustrySnapshotService:
    """Update `security_master.industry` and append daily `observed_snapshot` rows."""

    def __init__(self, database: LocalDatabase, *, cache_dir: Path | None = None) -> None:
        self.database = database
        self.cache_dir = Path(cache_dir) if cache_dir else None

    def status(self) -> dict[str, Any]:
        if not self.database.path.is_file():
            return {
                "classification_system": CLASSIFICATION_SYSTEM,
                "active_securities": 0,
                "current_industry_count": 0,
                "current_coverage_percent": 0.0,
                "history_rows": 0,
                "history_securities": 0,
                "history_days": 0,
                "earliest_effective_from": None,
                "latest_effective_from": None,
                "history_sufficient": False,
                "note": "本地数据库尚未初始化，行业历史覆盖为 0%。",
            }
        with self.database.connect(read_only=True) as conn:
            active, cur_cnt = conn.execute(
                """
                SELECT COUNT(*),
                       COUNT(*) FILTER (WHERE industry IS NOT NULL AND TRIM(industry) != '')
                FROM security_master WHERE status = 'active'
                """
            ).fetchone()
            h_rows, h_secs, h_days, min_d, max_d = conn.execute(
                """
                SELECT COUNT(*),
                       COUNT(DISTINCT security_id),
                       COUNT(DISTINCT effective_from),
                       MIN(effective_from),
                       MAX(effective_from)
                FROM security_industry_history
                """
            ).fetchone()
        active_n = int(active or 0)
        cur_n = int(cur_cnt or 0)
        h_days_n = int(h_days or 0)
        cov_pct = round(cur_n * 100.0 / active_n, 1) if active_n else 0.0
        sufficient = h_days_n >= 20 and int(h_secs or 0) > 0
        if int(h_rows or 0) == 0:
            note = (
                "尚无行业历史快照（security_industry_history 为空）。"
                "禁止使用当前行业分类回填历史日期，需按交易日持续积累。"
            )
        elif not sufficient:
            note = (
                f"行业历史快照仅积累 {h_days_n} 个日期（覆盖 {int(h_secs or 0)} 只证券），"
                "历史区间仍不足 20 个交易日；早于首个快照日的历史广度不包含行业指标。"
            )
        else:
            note = f"行业历史快照已积累 {h_days_n} 个日期（{min_d.isoformat()} ~ {max_d.isoformat()}）。"
        return {
            "classification_system": CLASSIFICATION_SYSTEM,
            "active_securities": active_n,
            "current_industry_count": cur_n,
            "current_coverage_percent": cov_pct,
            "history_rows": int(h_rows or 0),
            "history_securities": int(h_secs or 0),
            "history_days": h_days_n,
            "earliest_effective_from": min_d.isoformat() if min_d else None,
            "latest_effective_from": max_d.isoformat() if max_d else None,
            "history_sufficient": sufficient,
            "note": note,
        }

    def save_observed_snapshot(
        self,
        mapping: dict[str, dict[str, Any]],
        *,
        as_of: date,
        fetched_at: datetime | None = None,
        source_label: str = "eastmoney:industry_board",
        update_current_master: bool = True,
    ) -> dict[str, Any]:
        """Persist a daily observed industry snapshot without backdating historical records."""
        if not mapping:
            return {
                "status": "empty",
                "as_of": as_of.isoformat(),
                "source": source_label,
                "matched_securities": 0,
                "history_rows_written": 0,
                "master_updated": 0,
            }
        stamp = fetched_at or datetime.now(SHANGHAI)
        if stamp.tzinfo is not None:
            stamp_local = stamp.astimezone(SHANGHAI).replace(tzinfo=None)
        else:
            stamp_local = stamp
        # Strictly forbid backdating observed snapshots prior to `as_of`!
        if stamp_local.date() < as_of:
            raise ValueError("observed_snapshot 的采集时间早于生效日，禁止回填伪造历史行业")
        batch_id = f"ind-{as_of.isoformat()}-{uuid4().hex[:8]}"
        self.database.initialize()
        with self.database.connect() as conn:
            sec_rows = conn.execute(
                "SELECT security_id, symbol FROM security_master"
            ).fetchall()
            sym_to_id = {str(sym): str(sid) for sid, sym in sec_rows}

            history_params = []
            master_params = []
            matched = 0
            for sym, info in sorted(mapping.items()):
                sid = sym_to_id.get(str(sym).strip())
                if not sid:
                    continue
                ind_name = str(info.get("industry_name") or "").strip()
                if not ind_name:
                    continue
                matched += 1
                ind_code = info.get("industry_code")
                row_source = str(info.get("source") or source_label)
                rid = _record_id(sid, CLASSIFICATION_SYSTEM, as_of, ind_name)
                history_params.append(
                    (
                        rid,
                        sid,
                        CLASSIFICATION_SYSTEM,
                        str(ind_code) if ind_code else None,
                        ind_name,
                        as_of,
                        None,
                        stamp_local,
                        stamp_local,
                        "observed_snapshot",
                        row_source,
                        batch_id,
                    )
                )
                if update_current_master:
                    master_params.append((ind_name, sid))

            if history_params:
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO security_industry_history (
                        record_id, security_id, classification_system, industry_code,
                        industry_name, effective_from, effective_until, published_at,
                        knowledge_time, history_mode, source, source_batch_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    history_params,
                )
            if master_params:
                conn.executemany(
                    """
                    UPDATE security_master
                    SET industry = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE security_id = ?
                    """,
                    master_params,
                )

        return {
            "status": "succeeded" if matched > 0 else "empty",
            "as_of": as_of.isoformat(),
            "published_at": stamp_local.isoformat(timespec="seconds"),
            "knowledge_time": stamp_local.isoformat(timespec="seconds"),
            "history_mode": "observed_snapshot",
            "source": source_label,
            "batch_id": batch_id,
            "matched_securities": matched,
            "history_rows_written": len(history_params),
            "master_updated": len(master_params),
        }

    def refresh(
        self,
        *,
        as_of: date | None = None,
        source: str = "auto",
        provider: FreeIndustryProvider | None = None,
    ) -> dict[str, Any]:
        """Refresh observed industry snapshot using free sources.

        `source`:
          - `"local"`: offline read from local `market-heat-v1` / `market-boards-v1` matching `as_of`
          - `"eastmoney"`: free Eastmoney push2 industry board API
          - `"akshare"`: free AkShare industry board fallback
          - `"auto"`: try Eastmoney → matching-date local heat snapshot → AkShare
        """
        target_day = as_of or datetime.now(SHANGHAI).date()
        target_day_str = target_day.isoformat()
        mapping: dict[str, dict[str, Any]] = {}
        used_source = source
        source_date: str | None = target_day_str
        if source == "local":
            mapping, used, src_date = self._from_local_heat(target_day=target_day)
            if not mapping:
                if src_date and src_date != target_day_str:
                    raise ValueError(
                        f"本地行业快照日期（{src_date}）与目标日期（{target_day_str}）不一致，禁止旧快照冒充当日数据"
                    )
                raise ValueError(f"本地未找到 {target_day_str} 的行业板块成员快照")
            used_source = used or f"local:market-heat-v1:{src_date}"
            source_date = src_date
        elif source == "eastmoney":
            prov = provider or FreeIndustryProvider(pause_seconds=0.1)
            mapping = prov.fetch_eastmoney()
            used_source = "eastmoney:industry_board"
        elif source == "akshare":
            prov = provider or FreeIndustryProvider(pause_seconds=0.1)
            mapping = prov.fetch_akshare()
            used_source = "akshare:stock_board_industry_em"
        elif source == "auto":
            prov = provider or FreeIndustryProvider(pause_seconds=0.1)
            try:
                mapping = prov.fetch_eastmoney()
                used_source = "eastmoney:industry_board"
            except Exception:  # noqa: BLE001
                mapping = {}
            if not mapping:
                local_map, used, src_date = self._from_local_heat(target_day=target_day)
                if local_map and src_date == target_day_str:
                    mapping = local_map
                    used_source = used or f"local:market-heat-v1:{src_date}"
                    source_date = src_date
            if not mapping:
                mapping = prov.fetch_akshare()
                used_source = "akshare:stock_board_industry_em"
        else:
            raise ValueError(f"不支持的行业数据源：{source}")

        out = self.save_observed_snapshot(
            mapping,
            as_of=target_day,
            fetched_at=datetime.now(SHANGHAI),
            source_label=used_source,
        )
        out["source_date"] = source_date
        return out

    def _from_local_heat(
        self, *, target_day: date | None = None
    ) -> tuple[dict[str, dict[str, Any]], str | None, str | None]:
        """Load industry mapping from real `market-heat-v1` or `market-boards-v1` parquet.

        Strictly forbids returning a stale snapshot whose metadata date != `target_day`.
        """
        from ai_quant_assistant.providers.industry_classification import (
            read_industry_snapshot_from_heat_parquet,
        )

        if self.cache_dir is None:
            return {}, None, None
        target_str = target_day.isoformat() if target_day is not None else None
        candidate_roots = [
            self.cache_dir / "market-boards-v1",
            self.cache_dir / "market-heat-v1",
        ]
        if target_str is not None:
            for root in candidate_roots:
                exact = root / f"{target_str}.parquet"
                if exact.is_file():
                    mapping, note, src_date = read_industry_snapshot_from_heat_parquet(exact)
                    if mapping and src_date == target_str:
                        return mapping, note, src_date
                    if src_date and src_date != target_str:
                        return {}, note, src_date
        # Surface the newest available date strictly for mismatch error reporting; do NOT return its rows.
        newest_date: str | None = None
        for root in candidate_roots:
            if not root.exists():
                continue
            files = sorted(root.glob("????-??-??.parquet"))
            if files:
                _, _, src_date = read_industry_snapshot_from_heat_parquet(files[-1])
                if src_date and (newest_date is None or src_date > newest_date):
                    newest_date = src_date
        return {}, None, newest_date
