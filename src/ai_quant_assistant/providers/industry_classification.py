"""Free A-share industry classification provider (Eastmoney / local snapshot / AkShare).

Strictly provides CURRENT observed industry membership only. Never fabricates historical
point-in-time memberships for past trading dates.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from typing import Any

import pyarrow.parquet as pq

logger = logging.getLogger(__name__)

EASTMONEY_INDUSTRY_LIST_URL = "https://push2.eastmoney.com/api/qt/clist/get"
EASTMONEY_INDUSTRY_SOURCE = "eastmoney:industry_board"
LOCAL_HEAT_INDUSTRY_SOURCE = "local:market-heat-v1"
AKSHARE_INDUSTRY_SOURCE = "akshare:stock_board_industry_em"


def extract_industries_from_heat_snapshot(
    parquet_path,
) -> tuple[dict[str, dict[str, Any]], str | None]:
    """Read current industry tags already collected in a local `market-heat-v1/*.parquet` file.

    Returns `(mapping_by_symbol, source_note)` where each entry has
    `{"industry_name": str, "industry_code": None, "source": str}`.
    """
    import json
    from pathlib import Path

    path = Path(parquet_path)
    if not path.is_file():
        return {}, None
    table = pq.read_table(
        path,
        columns=["key", "kind", "payload"],
        filters=[("kind", "=", "stock")],
        use_threads=False,
    )
    out: dict[str, dict[str, Any]] = {}
    for row in table.to_pylist():
        code = str(row.get("key") or "").strip()
        if not re.fullmatch(r"[0-9]{6}", code):
            continue
        try:
            payload = json.loads(row.get("payload") or "{}")
        except (TypeError, ValueError):
            continue
        ind = str(payload.get("industry") or "").strip()
        if not ind or ind in ("-", "--"):
            continue
        out[code] = {
            "industry_name": ind,
            "industry_code": None,
            "source": LOCAL_HEAT_INDUSTRY_SOURCE,
        }
    return out, f"{LOCAL_HEAT_INDUSTRY_SOURCE}:{path.stem}"


class FreeIndustryProvider:
    """Fetch current A-share industry classification from free sources with bounded pacing."""

    def __init__(
        self,
        *,
        akshare_module=None,
        request_fn: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
        pause_seconds: float = 0.0,
    ) -> None:
        self._ak = akshare_module
        self._request_fn = request_fn
        self.pause_seconds = max(0.0, float(pause_seconds))

    def fetch_eastmoney(self, *, max_boards: int = 200) -> dict[str, dict[str, Any]]:
        """Fetch industry membership using Eastmoney's public push2 industry board endpoints."""
        import time

        if self._request_fn is None:
            from ai_quant_assistant.providers.market_heat import HeatFeed

            feed = HeatFeed()
            req = feed.request
        else:
            req = self._request_fn

        board_data = req(
            EASTMONEY_INDUSTRY_LIST_URL,
            {
                "pn": 1,
                "pz": min(200, max_boards),
                "po": 1,
                "np": 1,
                "fltt": 2,
                "invt": 2,
                "fid": "f3",
                "fs": "m:90 t:2 f:!50",
                "fields": "f12,f14",
            },
        )
        boards = board_data.get("diff") or []
        mapping: dict[str, dict[str, Any]] = {}
        for item in boards[:max_boards]:
            bcode = str(item.get("f12") or "").strip()
            bname = str(item.get("f14") or "").strip()
            if not bcode or not bname or bname in ("-", "--"):
                continue
            if self.pause_seconds > 0:
                time.sleep(self.pause_seconds)
            cons = req(
                EASTMONEY_INDUSTRY_LIST_URL,
                {
                    "pn": 1,
                    "pz": 2000,
                    "po": 1,
                    "np": 1,
                    "fltt": 2,
                    "invt": 2,
                    "fid": "f12",
                    "fs": f"b:{bcode} f:!50",
                    "fields": "f12,f14",
                },
            )
            for stock in cons.get("diff") or []:
                sym = str(stock.get("f12") or "").strip()
                if re.fullmatch(r"[0-9]{6}", sym) and sym not in mapping:
                    mapping[sym] = {
                        "industry_name": bname,
                        "industry_code": bcode,
                        "source": EASTMONEY_INDUSTRY_SOURCE,
                    }
        return mapping

    def fetch_akshare(self) -> dict[str, dict[str, Any]]:
        """Fallback free industry fetcher using AkShare Eastmoney industry boards."""
        import time

        ak = self._ak
        if ak is None:
            import akshare as ak  # type: ignore[no-redef]

        boards = ak.stock_board_industry_name_em()
        mapping: dict[str, dict[str, Any]] = {}
        for _, row in boards.iterrows():
            bname = str(row.get("板块名称") or "").strip()
            bcode = str(row.get("板块代码") or "").strip() or None
            if not bname:
                continue
            if self.pause_seconds > 0:
                time.sleep(self.pause_seconds)
            cons = ak.stock_board_industry_cons_em(symbol=bname)
            for _, srow in cons.iterrows():
                sym = str(srow.get("代码") or "").strip().zfill(6)
                if re.fullmatch(r"[0-9]{6}", sym) and sym not in mapping:
                    mapping[sym] = {
                        "industry_name": bname,
                        "industry_code": bcode,
                        "source": AKSHARE_INDUSTRY_SOURCE,
                    }
        return mapping
