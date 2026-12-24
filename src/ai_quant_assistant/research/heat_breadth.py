"""Pure market breadth calculator & vectorized DuckDB query helper.

Strictly uses closes on or before `day` with zero gap filling and independent denominators.
Suspended stocks are strictly excluded from MA20, MA60, 252d high, 60d low, advance, and median metrics.
"""

from __future__ import annotations

from collections import defaultdict
from statistics import fmean, median


def _rate(num: int, den: int) -> float | None:
    if den <= 0:
        return None
    return round(100.0 * num / den, 1)


BREADTH_COVERAGE_MIN = 70.0
BREADTH_COVERAGE_LOW = 90.0


def classify_breadth_coverage(
    coverage: float | None,
    denominator: int | None = None,
    target_count: int | None = None,
) -> dict:
    """Classify sample coverage for breadth indicators using unrounded ratio.

    - `< 70%` (or 0 valid samples): `insufficient_sample` ("样本不足")
    - `70% <= coverage < 90%`: `low_coverage` ("覆盖不足")
    - `>= 90%`: `ok` ("覆盖充足")
    """
    if denominator is not None and target_count is not None:
        if target_count <= 0 or denominator <= 0:
            return dict(
                status="unavailable",
                label="样本不足",
                sufficient=False,
                note="有效样本为 0，暂不可代表全市场广度。",
            )
        actual = denominator * 100.0 / target_count
        scope = f"（有效 {denominator}/{target_count} 只）"
    elif coverage is None or (denominator is not None and denominator <= 0):
        return dict(
            status="unavailable",
            label="样本不足",
            sufficient=False,
            note="有效样本为 0，暂不可代表全市场广度。",
        )
    else:
        actual = float(coverage)
        scope = ""
    disp = coverage if coverage is not None else round(actual, 1)
    if actual < BREADTH_COVERAGE_MIN:
        disp_str = f"{actual:.2f}%" if round(actual, 1) >= BREADTH_COVERAGE_MIN else f"{disp:.1f}%"
        return dict(
            status="insufficient_sample",
            label="样本不足",
            sufficient=False,
            note=f"覆盖率 {disp_str} < 70%{scope}，样本不足，不可代表全市场广度。",
        )
    if actual < BREADTH_COVERAGE_LOW:
        disp_str = f"{actual:.2f}%" if round(actual, 1) >= BREADTH_COVERAGE_LOW else f"{disp:.1f}%"
        return dict(
            status="low_coverage",
            label="覆盖不足",
            sufficient=True,
            note=f"覆盖率 {disp_str}（70%–90%）{scope}，覆盖不足，请结合分母谨慎参考。",
        )
    return dict(
        status="ok",
        label="覆盖充足",
        sufficient=True,
        note=None,
    )


def compute_breadth(
    day: str,
    universe: list[dict],
    close_series: dict[str, list[float | None]],
    *,
    benchmark_change: float | None = None,
    price_basis: str = "qfq",
    scope_note: str = "当日可核验 A 股样本（含正常交易股，ST/停牌单独标记）",
) -> dict:
    """Compute breadth strictly from trailing close arrays ending at `day`.

    Suspended stocks (`trade_status == 'suspended'`) are excluded from ALL indicator denominators
    (MA20, MA60, 252d high, 60d low, advance, median, industry breadth).
    """
    target_count = len(universe)
    ma20_num = ma20_den = 0
    ma60_num = ma60_den = 0
    hi252_num = hi252_den = 0
    lo60_num = lo60_den = 0
    adv_num = adv_den = 0
    changes: list[float] = []
    industry_changes: dict[str, list[float]] = defaultdict(list)
    samples = []
    excluded_reasons = dict(
        missing_quote=0,
        suspended=0,
        insufficient_ma20=0,
        insufficient_ma60=0,
        insufficient_hi252=0,
    )

    for stock in sorted(universe, key=lambda s: s["code"]):
        code = stock["code"]
        name = stock.get("name") or code
        ind = (stock.get("industry") or "").strip()
        status = stock.get("trade_status") or "trading"
        chg = stock.get("change")
        closes = close_series.get(code) or []
        reasons = []

        if status == "suspended":
            excluded_reasons["suspended"] += 1
            reasons.append("停牌（已从均线/新高/新低/涨跌统计排除）")
            samples.append(
                dict(
                    code=code,
                    name=name,
                    industry=ind or None,
                    industry_source=stock.get("industry_source"),
                    is_st=bool(stock.get("is_st")),
                    trade_status=status,
                    change=None,
                    above_ma20=None,
                    above_ma60=None,
                    is_high252=None,
                    is_low60=None,
                    included=False,
                    exclude_reasons=reasons,
                )
            )
            continue

        if chg is None:
            excluded_reasons["missing_quote"] += 1
            reasons.append("缺当日行情")
        else:
            adv_den += 1
            if float(chg) > 0:
                adv_num += 1
            changes.append(float(chg))
            if ind:
                industry_changes[ind].append(float(chg))

        def trailing_valid(n: int, seq=closes) -> list[float] | None:
            if len(seq) < n:
                return None
            window = seq[-n:]
            if any(v is None for v in window):
                return None
            return [float(v) for v in window]

        w20 = trailing_valid(20)
        above_ma20 = None
        if w20 is None:
            excluded_reasons["insufficient_ma20"] += 1
            reasons.append("MA20 历史不足/缺口")
        else:
            ma20_den += 1
            above_ma20 = w20[-1] > fmean(w20)
            if above_ma20:
                ma20_num += 1

        w60 = trailing_valid(60)
        above_ma60 = None
        is_low60 = None
        if w60 is None:
            excluded_reasons["insufficient_ma60"] += 1
            reasons.append("MA60/60日低点 历史不足/缺口")
        else:
            ma60_den += 1
            above_ma60 = w60[-1] > fmean(w60)
            if above_ma60:
                ma60_num += 1
            lo60_den += 1
            # Strictly below previous 59 closes (equal does NOT count).
            is_low60 = w60[-1] < min(w60[:-1])
            if is_low60:
                lo60_num += 1

        w252 = trailing_valid(252)
        is_high252 = None
        if w252 is None:
            excluded_reasons["insufficient_hi252"] += 1
            reasons.append("252日新高 历史不足/缺口")
        else:
            hi252_den += 1
            # Strictly above previous 251 closes (equal does NOT count).
            is_high252 = w252[-1] > max(w252[:-1])
            if is_high252:
                hi252_num += 1

        samples.append(
            dict(
                code=code,
                name=name,
                industry=ind or None,
                industry_source=stock.get("industry_source"),
                is_st=bool(stock.get("is_st")),
                trade_status=status,
                change=round(float(chg), 2) if chg is not None else None,
                above_ma20=above_ma20,
                above_ma60=above_ma60,
                is_high252=is_high252,
                is_low60=is_low60,
                included=(not reasons),
                exclude_reasons=reasons,
            )
        )

    ind_rows = []
    ind_up = 0
    for ind_name in sorted(industry_changes):
        vals = industry_changes[ind_name]
        avg = fmean(vals)
        is_up = avg > 0
        if is_up:
            ind_up += 1
        ind_rows.append(
            dict(
                industry=ind_name,
                member_count=len(vals),
                equal_weight_change=round(avg, 2),
                is_up=is_up,
            )
        )
    ind_rows.sort(key=lambda r: (-r["equal_weight_change"], r["industry"]))
    median_chg = round(float(median(changes)), 2) if changes else None
    index_up_median_down = (
        benchmark_change is not None
        and median_chg is not None
        and benchmark_change > 0
        and median_chg < 0
    )

    ma20_cov = _rate(ma20_den, target_count)
    ma60_cov = _rate(ma60_den, target_count)
    hi252_cov = _rate(hi252_den, target_count)
    lo60_cov = _rate(lo60_den, target_count)
    adv_cov = _rate(adv_den, target_count)
    ma20_cls = classify_breadth_coverage(ma20_cov, ma20_den, target_count)
    ma60_cls = classify_breadth_coverage(ma60_cov, ma60_den, target_count)
    hi252_cls = classify_breadth_coverage(hi252_cov, hi252_den, target_count)
    lo60_cls = classify_breadth_coverage(lo60_cov, lo60_den, target_count)
    adv_cls = classify_breadth_coverage(adv_cov, adv_den, target_count)

    return dict(
        date=day,
        price_basis=price_basis,
        scope_note=scope_note,
        target_count=target_count,
        coverage=ma20_cov,
        coverage_status=ma20_cls["status"],
        coverage_label=ma20_cls["label"],
        coverage_sufficient=ma20_cls["sufficient"],
        coverage_note=ma20_cls["note"],
        benchmark_change=round(float(benchmark_change), 2)
        if benchmark_change is not None
        else None,
        median_change=median_chg,
        index_up_median_down=bool(index_up_median_down),
        ma20=dict(
            numerator=ma20_num,
            denominator=ma20_den,
            rate=_rate(ma20_num, ma20_den),
            coverage=ma20_cov,
            coverage_status=ma20_cls["status"],
            coverage_label=ma20_cls["label"],
        ),
        ma60=dict(
            numerator=ma60_num,
            denominator=ma60_den,
            rate=_rate(ma60_num, ma60_den),
            coverage=ma60_cov,
            coverage_status=ma60_cls["status"],
            coverage_label=ma60_cls["label"],
        ),
        high252=dict(
            count=hi252_num,
            denominator=hi252_den,
            rate=_rate(hi252_num, hi252_den),
            coverage=hi252_cov,
            coverage_status=hi252_cls["status"],
            coverage_label=hi252_cls["label"],
        ),
        low60=dict(
            count=lo60_num,
            denominator=lo60_den,
            rate=_rate(lo60_num, lo60_den),
            coverage=lo60_cov,
            coverage_status=lo60_cls["status"],
            coverage_label=lo60_cls["label"],
        ),
        advance=dict(
            numerator=adv_num,
            denominator=adv_den,
            rate=_rate(adv_num, adv_den),
            coverage=adv_cov,
            coverage_status=adv_cls["status"],
            coverage_label=adv_cls["label"],
        ),
        industry_breadth=dict(
            up_count=ind_up,
            total_count=len(ind_rows),
            rate=_rate(ind_up, len(ind_rows)),
            rows=ind_rows,
        ),
        excluded_reasons=excluded_reasons,
        samples=samples,
    )


def resolve_backfill_window(
    conn,
    *,
    target_days: int = 252,
    start_date: str | None = None,
    end_date: str | None = None,
    today: str | None = None,
) -> tuple[str, str]:
    """Resolve one canonical `(window_start, window_end)` shared by preview, confirm, and execute.

    - When `end_date` is omitted, anchor on the latest open SSE trading day `<= today`
      (falling back to the latest `published_daily_bar` qfq date, then `today`).
    - When `start_date` is omitted, take the exact `target_days`-th most recent open SSE
      trading day `<= window_end` (falling back to `window_end - 400 days`).
    """
    from datetime import date as _date
    from datetime import timedelta as _td

    today_str = today or _date.today().isoformat()
    if end_date:
        win_end = str(end_date)
    else:
        cal_end = conn.execute(
            "SELECT MAX(trade_date) FROM trading_calendar "
            "WHERE exchange = 'SSE' AND is_open = TRUE AND trade_date <= ?",
            [today_str],
        ).fetchone()
        if cal_end and cal_end[0] is not None:
            win_end = (
                cal_end[0].isoformat() if hasattr(cal_end[0], "isoformat") else str(cal_end[0])
            )
        else:
            bar_end = conn.execute(
                "SELECT MAX(trade_date) FROM published_daily_bar "
                "WHERE adjustment = 'qfq' AND close IS NOT NULL AND trade_date <= ?",
                [today_str],
            ).fetchone()
            if bar_end and bar_end[0] is not None:
                win_end = (
                    bar_end[0].isoformat() if hasattr(bar_end[0], "isoformat") else str(bar_end[0])
                )
            else:
                win_end = today_str

    if start_date:
        win_start = str(start_date)
    else:
        cal_rows = conn.execute(
            "SELECT trade_date FROM trading_calendar "
            "WHERE exchange = 'SSE' AND is_open = TRUE AND trade_date <= ? "
            "ORDER BY trade_date DESC LIMIT ?",
            [win_end, int(target_days)],
        ).fetchall()
        if cal_rows:
            oldest = cal_rows[-1][0]
            win_start = oldest.isoformat() if hasattr(oldest, "isoformat") else str(oldest)
        else:
            win_start = (_date.fromisoformat(win_end) - _td(days=400)).isoformat()

    if win_start > win_end:
        win_start = win_end
    return win_start, win_end


def inspect_backfill_coverage(
    conn,
    *,
    target_days: int = 252,
    start_date: str | None = None,
    end_date: str | None = None,
    today: str | None = None,
) -> dict:
    """Measure real per-security valid qfq coverage strictly inside the target trading window.

    Stale bars outside `[window_start, window_end]` are excluded so old history can never mask
    recent gaps. Does NOT swallow database exceptions — callers must surface errors explicitly.
    """
    win_start, win_end = resolve_backfill_window(
        conn,
        target_days=target_days,
        start_date=start_date,
        end_date=end_date,
        today=today,
    )

    # When calendar open days exist in [win_start, win_end], restrict strictly to the latest
    # `target_days` open days ending at `win_end` so even an explicit wider range cannot let
    # older bars offset recent missing sessions.
    cal_window = conn.execute(
        "SELECT trade_date FROM trading_calendar "
        "WHERE exchange = 'SSE' AND is_open = TRUE AND trade_date >= ? AND trade_date <= ? "
        "ORDER BY trade_date DESC LIMIT ?",
        [win_start, win_end, int(target_days)],
    ).fetchall()
    if cal_window:
        eval_start = (
            cal_window[-1][0].isoformat()
            if hasattr(cal_window[-1][0], "isoformat")
            else str(cal_window[-1][0])
        )
        eval_end = (
            cal_window[0][0].isoformat()
            if hasattr(cal_window[0][0], "isoformat")
            else str(cal_window[0][0])
        )
    else:
        eval_start, eval_end = win_start, win_end

    rows = conn.execute(
        """
        SELECT s.symbol, COUNT(DISTINCT b.trade_date) AS bar_days
        FROM security_master s
        LEFT JOIN published_daily_bar b
          ON b.security_id = s.security_id
         AND b.adjustment = 'qfq'
         AND b.close IS NOT NULL
         AND b.trade_date >= ? AND b.trade_date <= ?
        GROUP BY s.symbol
        ORDER BY s.symbol
        """,
        [eval_start, eval_end],
    ).fetchall()
    all_symbols = [str(r[0]) for r in rows if r[0]]
    covered_symbols = [str(r[0]) for r in rows if r[0] and int(r[1] or 0) >= target_days]
    uncovered_symbols = [str(r[0]) for r in rows if r[0] and int(r[1] or 0) < target_days]
    total_missing_bars = sum(max(0, target_days - int(r[1] or 0)) for r in rows if r[0])

    mkt = conn.execute(
        "SELECT COUNT(DISTINCT trade_date), MIN(trade_date), MAX(trade_date) "
        "FROM published_daily_bar "
        "WHERE adjustment = 'qfq' AND close IS NOT NULL AND trade_date >= ? AND trade_date <= ?",
        [eval_start, eval_end],
    ).fetchone()
    avail_days = int(mkt[0] or 0) if mkt else 0
    earliest = mkt[1].isoformat() if (mkt and mkt[1] is not None) else None
    latest = mkt[2].isoformat() if (mkt and mkt[2] is not None) else None

    return dict(
        window_start=win_start,
        window_end=win_end,
        eval_start=eval_start,
        eval_end=eval_end,
        all_symbols=all_symbols,
        covered_symbols=covered_symbols,
        uncovered_symbols=uncovered_symbols,
        security_count=len(all_symbols),
        covered_security_count=len(covered_symbols),
        uncovered_security_count=len(uncovered_symbols),
        available_days=avail_days,
        earliest_date=earliest,
        latest_date=latest,
        total_missing_bars=total_missing_bars,
    )


def build_backfill_plan(
    *,
    price_basis: str,
    source: str,
    available_days: int,
    security_count: int = 0,
    covered_security_count: int | None = None,
    uncovered_security_count: int | None = None,
    total_missing_bars: int | None = None,
    earliest_date: str | None = None,
    latest_date: str | None = None,
    window_start: str | None = None,
    window_end: str | None = None,
    missing_calendar_days: int | None = None,
    target_days: int = 252,
    batch_size: int = 50,
    mode: str = "incremental",
    note: str = "",
) -> dict:
    """Build a transparent, read-only historical backfill plan aligned with per-security coverage."""
    missing_to_target = max(0, target_days - available_days)
    if mode not in ("incremental", "resync"):
        mode = "incremental"

    if uncovered_security_count is not None:
        scope_count = security_count if mode == "resync" else uncovered_security_count
        needs_work = (security_count > 0) if mode == "resync" else (uncovered_security_count > 0)
        est_rows = (
            (security_count * target_days)
            if mode == "resync"
            else (
                int(total_missing_bars)
                if total_missing_bars is not None
                else uncovered_security_count * max(1, missing_to_target)
            )
        )
    else:
        scope_count = security_count if security_count > 0 else 5000
        needs_work = (security_count > 0) if mode == "resync" else (missing_to_target > 0)
        est_rows = (
            scope_count * target_days if mode == "resync" else missing_to_target * scope_count
        )

    est_disk_mb = round(est_rows * 64 / (1024 * 1024), 1)
    est_batches = (
        (scope_count + batch_size - 1) // batch_size if needs_work and scope_count > 0 else 0
    )

    if note:
        plan_note = note
    elif mode == "resync":
        plan_note = (
            f"重新同步模式：将按每批 {batch_size} 只重新拉取全部 {scope_count} 只证券（约 {est_batches} 批，{est_disk_mb} MB）。"
            if needs_work
            else "本地 security_master 为空，无法执行重新同步。"
        )
    elif uncovered_security_count is not None:
        if uncovered_security_count > 0:
            plan_note = (
                f"增量补齐模式：共 {security_count} 只证券，已达 {target_days} 日 {covered_security_count} 只，"
                f"待补 {uncovered_security_count} 只（按每批 {batch_size} 只约 {est_batches} 批、新增 {est_disk_mb} MB）。"
            )
        else:
            plan_note = (
                f"增量补齐模式：全部 {security_count} 只在库证券均已覆盖目标窗口内 {target_days} 个有效交易日，无需执行增量补齐；"
                "如需强制全量刷新，请选择「重新同步」。"
            )
    else:
        plan_note = (
            f"距离 {target_days} 日窗口尚缺 {missing_to_target} 个交易日，按每批 {batch_size} 只估算约 {est_batches} 批、新增 {est_disk_mb} MB。"
            if needs_work
            else f"已覆盖 {available_days} 个交易日，满足 {target_days} 日新高窗口。"
        )

    return dict(
        mode=mode,
        price_basis=price_basis,
        source=source,
        available_days=available_days,
        target_days=target_days,
        security_count=security_count,
        covered_security_count=covered_security_count,
        uncovered_security_count=uncovered_security_count,
        scope_security_count=scope_count if needs_work else 0,
        window_start=window_start,
        window_end=window_end,
        earliest_date=earliest_date,
        latest_date=latest_date,
        missing_calendar_days=missing_calendar_days,
        missing_to_target=missing_to_target,
        batch_size=batch_size,
        estimated_batches=est_batches,
        estimated_rows=est_rows,
        estimated_disk_mb=est_disk_mb,
        estimated_peak_ram_mb=256 if scope_count >= 4000 else 128,
        can_execute=bool(needs_work),
        status="ready" if needs_work else "complete",
        note=plan_note,
    )


def compute_breadth_from_duckdb(
    conn,
    selected: str,
    window_start: str,
    eval_start: str,
    *,
    calendar_days: list[str] | None = None,
    calendar_verified: bool = True,
    include_samples: bool = True,
) -> tuple[list[dict], dict]:
    """Vectorized DuckDB breadth computation joining the REAL schema (Schema v23).

    Guarantees:
    - Rolling windows (MA20, MA60, 60d low, 252d high) use `RANGE BETWEEN` on SSE
      `trading_calendar` ordinal `cal_idx`, NEVER `ROWS BETWEEN`, so missing or
      suspended (`volume <= 0`) sessions CANNOT be bridged with older bars.
    - Historical suspension is determined SOLELY from `published_daily_bar.volume <= 0`
      on that exact `trade_date`, NEVER from current `security_master.status`.
    - Historical industry membership enforces `knowledge_time <= selected` AND
      `published_at <= selected` (with transparent labeling when falling back to
      `security_master` current snapshot).
    - When `calendar_verified` is False, rolling indicators (MA20/MA60/high252/low60)
      are paused (`rate=None`, `denominator=0`).
    """
    # Step 1: CSI 300 daily returns (only when adjacent trading days are consecutive).
    bench_map: dict[str, float | None] = {}
    bench_latest_date: str | None = None
    if calendar_verified:
        bench_rows = conn.execute(
            """
            WITH cal AS (
                SELECT
                    trade_date,
                    ROW_NUMBER() OVER (ORDER BY trade_date)::BIGINT AS cal_idx
                FROM trading_calendar
                WHERE exchange = 'SSE'
                  AND is_open
                  AND source NOT LIKE 'fixture%'
                  AND trade_date BETWEEN ? AND ?
            ),
            b AS (
                SELECT
                    bar.trade_date,
                    c.cal_idx,
                    bar.close,
                    LAG(c.cal_idx) OVER (ORDER BY c.cal_idx) AS prev_idx,
                    LAG(bar.close) OVER (ORDER BY c.cal_idx) AS prev_close
                FROM published_benchmark_daily_bar bar
                JOIN benchmark_master m USING (benchmark_id)
                JOIN cal c USING (trade_date)
                WHERE m.symbol IN ('csi000300', '000300')
                  AND bar.trade_date BETWEEN ? AND ?
            )
            SELECT trade_date,
                   CASE
                       WHEN prev_idx = cal_idx - 1 AND prev_close > 0
                       THEN ROUND((close / prev_close - 1.0) * 100.0, 4)
                       ELSE NULL
                   END AS pct_chg
            FROM b
            ORDER BY trade_date
            """,
            [window_start, selected, window_start, selected],
        ).fetchall()
        bench_map = {
            r[0].isoformat(): (float(r[1]) if r[1] is not None else None) for r in bench_rows
        }
        try:
            b_max = conn.execute(
                """SELECT MAX(bar.trade_date)
                   FROM published_benchmark_daily_bar bar
                   JOIN benchmark_master m USING (benchmark_id)
                   WHERE m.symbol IN ('csi000300', '000300')
                     AND bar.trade_date <= ?""",
                [selected],
            ).fetchone()
            if b_max and b_max[0] is not None:
                bench_latest_date = b_max[0].isoformat()
        except Exception:
            bench_latest_date = None

    # Step 2: Rolling history via strict `cal_idx` RANGE BETWEEN windows (only when verified!).
    agg_map: dict[str, dict] = {}
    if calendar_verified:
        agg_rows = conn.execute(
            """
            WITH cal AS (
                SELECT
                    trade_date,
                    ROW_NUMBER() OVER (ORDER BY trade_date)::BIGINT AS cal_idx
                FROM trading_calendar
                WHERE exchange = 'SSE'
                  AND is_open
                  AND source NOT LIKE 'fixture%'
                  AND trade_date BETWEEN ? AND ?
            ),
            bars AS (
                SELECT
                    b.security_id,
                    b.trade_date,
                    c.cal_idx,
                    CASE WHEN b.volume > 0 THEN b.close ELSE NULL END AS active_close
                FROM published_daily_bar b
                JOIN cal c USING (trade_date)
                JOIN security_master s USING (security_id)
                WHERE b.adjustment = 'qfq'
                  AND b.trade_date BETWEEN ? AND ?
                  AND (s.list_date IS NULL OR s.list_date <= b.trade_date)
                  AND (s.delist_date IS NULL OR s.delist_date >= b.trade_date)
            ),
            active_seq AS (
                SELECT
                    security_id,
                    trade_date,
                    cal_idx,
                    active_close,
                    CASE
                        WHEN active_close IS NOT NULL
                         AND LAG(cal_idx) OVER (PARTITION BY security_id ORDER BY cal_idx) = cal_idx - 1
                         AND LAG(active_close) OVER (PARTITION BY security_id ORDER BY cal_idx) > 0
                        THEN (active_close / LAG(active_close) OVER (PARTITION BY security_id ORDER BY cal_idx) - 1.0) * 100.0
                        ELSE NULL
                    END AS pct_chg,
                    COUNT(active_close) OVER (
                        PARTITION BY security_id ORDER BY cal_idx
                        RANGE BETWEEN 19 PRECEDING AND CURRENT ROW
                    ) AS cnt20,
                    AVG(active_close) OVER (
                        PARTITION BY security_id ORDER BY cal_idx
                        RANGE BETWEEN 19 PRECEDING AND CURRENT ROW
                    ) AS ma20,
                    COUNT(active_close) OVER (
                        PARTITION BY security_id ORDER BY cal_idx
                        RANGE BETWEEN 59 PRECEDING AND CURRENT ROW
                    ) AS cnt60,
                    AVG(active_close) OVER (
                        PARTITION BY security_id ORDER BY cal_idx
                        RANGE BETWEEN 59 PRECEDING AND CURRENT ROW
                    ) AS ma60,
                    MIN(active_close) OVER (
                        PARTITION BY security_id ORDER BY cal_idx
                        RANGE BETWEEN 59 PRECEDING AND 1 PRECEDING
                    ) AS prev_min59,
                    COUNT(active_close) OVER (
                        PARTITION BY security_id ORDER BY cal_idx
                        RANGE BETWEEN 251 PRECEDING AND CURRENT ROW
                    ) AS cnt252,
                    MAX(active_close) OVER (
                        PARTITION BY security_id ORDER BY cal_idx
                        RANGE BETWEEN 251 PRECEDING AND 1 PRECEDING
                    ) AS prev_max251
                FROM bars
            )
            SELECT
                trade_date,
                SUM(CASE WHEN active_close IS NOT NULL THEN 1 ELSE 0 END) AS trading_count,
                SUM(CASE WHEN active_close IS NOT NULL AND pct_chg IS NOT NULL THEN 1 ELSE 0 END) AS adv_den,
                SUM(CASE WHEN active_close IS NOT NULL AND pct_chg > 0 THEN 1 ELSE 0 END) AS adv_num,
                MEDIAN(CASE WHEN active_close IS NOT NULL THEN pct_chg ELSE NULL END) AS median_chg,
                SUM(CASE WHEN active_close IS NOT NULL AND cnt20 = 20 THEN 1 ELSE 0 END) AS ma20_den,
                SUM(CASE WHEN active_close IS NOT NULL AND cnt20 = 20 AND active_close > ma20 THEN 1 ELSE 0 END) AS ma20_num,
                SUM(CASE WHEN active_close IS NOT NULL AND cnt60 = 60 THEN 1 ELSE 0 END) AS ma60_den,
                SUM(CASE WHEN active_close IS NOT NULL AND cnt60 = 60 AND active_close > ma60 THEN 1 ELSE 0 END) AS ma60_num,
                SUM(CASE WHEN active_close IS NOT NULL AND cnt60 = 60 AND prev_min59 IS NOT NULL AND active_close < prev_min59 THEN 1 ELSE 0 END) AS lo60_num,
                SUM(CASE WHEN active_close IS NOT NULL AND cnt252 = 252 THEN 1 ELSE 0 END) AS hi252_den,
                SUM(CASE WHEN active_close IS NOT NULL AND cnt252 = 252 AND prev_max251 IS NOT NULL AND active_close > prev_max251 THEN 1 ELSE 0 END) AS hi252_num
            FROM active_seq
            WHERE trade_date BETWEEN ? AND ?
            GROUP BY trade_date
            ORDER BY trade_date
            """,
            [window_start, selected, window_start, selected, eval_start, selected],
        ).fetchall()

        for row in agg_rows:
            dstr = row[0].isoformat()
            bchg = bench_map.get(dstr)
            med = round(float(row[4]), 2) if row[4] is not None else None
            ma20_den = int(row[5] or 0)
            ma20_num = int(row[6] or 0)
            ma60_den = int(row[7] or 0)
            ma60_num = int(row[8] or 0)
            lo60_num = int(row[9] or 0)
            hi252_den = int(row[10] or 0)
            hi252_num = int(row[11] or 0)
            agg_map[dstr] = dict(
                date=dstr,
                trading_count=int(row[1] or 0),
                adv_den=int(row[2] or 0),
                adv_num=int(row[3] or 0),
                median_change=med,
                benchmark_change=round(bchg, 2) if bchg is not None else None,
                index_up_median_down=bool(
                    bchg is not None and med is not None and bchg > 0 and med < 0
                ),
                ma20_den=ma20_den,
                ma20_num=ma20_num,
                ma20_rate=_rate(ma20_num, ma20_den),
                ma60_den=ma60_den,
                ma60_num=ma60_num,
                ma60_rate=_rate(ma60_num, ma60_den),
                lo60_num=lo60_num,
                lo60_den=ma60_den,
                hi252_num=hi252_num,
                hi252_den=hi252_den,
                missing=False,
            )

    # Align history strictly to trading calendar dates (leaving missing days blank!).
    timeline = (
        [d for d in calendar_days if eval_start <= d <= selected]
        if calendar_days
        else (sorted(agg_map) if agg_map else [selected])
    )
    history = []
    for d in timeline:
        item = agg_map.get(d)
        if item is None:
            history.append(
                dict(
                    date=d,
                    ma20_rate=None,
                    ma60_rate=None,
                    benchmark_change=round(bench_map[d], 2)
                    if bench_map.get(d) is not None
                    else None,
                    median_change=None,
                    index_up_median_down=False,
                    missing=True,
                )
            )
        else:
            history.append(
                dict(
                    date=d,
                    ma20_rate=item["ma20_rate"],
                    ma60_rate=item["ma60_rate"],
                    benchmark_change=item["benchmark_change"],
                    median_change=item["median_change"],
                    index_up_median_down=item["index_up_median_down"],
                    missing=False,
                )
            )

    # Step 3: Point-in-time universe, industry (knowledge_time <= selected), and per-stock details.
    if calendar_verified:
        detail_rows = conn.execute(
            """
            WITH cal AS (
                SELECT
                    trade_date,
                    ROW_NUMBER() OVER (ORDER BY trade_date)::BIGINT AS cal_idx
                FROM trading_calendar
                WHERE exchange = 'SSE'
                  AND is_open
                  AND source NOT LIKE 'fixture%'
                  AND trade_date BETWEEN ? AND ?
            ),
            pit_ind AS (
                SELECT
                    security_id,
                    industry_name,
                    history_mode,
                    ROW_NUMBER() OVER (
                        PARTITION BY security_id
                        ORDER BY
                            CASE WHEN history_mode = 'verified_history' THEN 0 ELSE 1 END,
                            effective_from DESC,
                            knowledge_time DESC
                    ) AS rn
                FROM security_industry_history
                WHERE effective_from <= ?
                  AND (effective_until IS NULL OR effective_until >= ?)
                  AND CAST(published_at AS DATE) <= ?
                  AND CAST(knowledge_time AS DATE) <= ?
            ),
            bars AS (
                SELECT
                    b.security_id,
                    b.trade_date,
                    c.cal_idx,
                    b.close,
                    b.volume,
                    CASE WHEN b.volume > 0 THEN b.close ELSE NULL END AS active_close
                FROM published_daily_bar b
                JOIN cal c USING (trade_date)
                JOIN security_master s USING (security_id)
                WHERE b.adjustment = 'qfq'
                  AND b.trade_date BETWEEN ? AND ?
                  AND (s.list_date IS NULL OR s.list_date <= b.trade_date)
                  AND (s.delist_date IS NULL OR s.delist_date >= b.trade_date)
            ),
            active_seq AS (
                SELECT
                    security_id,
                    trade_date,
                    cal_idx,
                    CASE
                        WHEN LAG(cal_idx) OVER (PARTITION BY security_id ORDER BY cal_idx) = cal_idx - 1
                        THEN LAG(active_close) OVER (PARTITION BY security_id ORDER BY cal_idx)
                        ELSE NULL
                    END AS prev_close,
                    COUNT(active_close) OVER (
                        PARTITION BY security_id ORDER BY cal_idx
                        RANGE BETWEEN 19 PRECEDING AND CURRENT ROW
                    ) AS cnt20,
                    AVG(active_close) OVER (
                        PARTITION BY security_id ORDER BY cal_idx
                        RANGE BETWEEN 19 PRECEDING AND CURRENT ROW
                    ) AS ma20,
                    COUNT(active_close) OVER (
                        PARTITION BY security_id ORDER BY cal_idx
                        RANGE BETWEEN 59 PRECEDING AND CURRENT ROW
                    ) AS cnt60,
                    AVG(active_close) OVER (
                        PARTITION BY security_id ORDER BY cal_idx
                        RANGE BETWEEN 59 PRECEDING AND CURRENT ROW
                    ) AS ma60,
                    MIN(active_close) OVER (
                        PARTITION BY security_id ORDER BY cal_idx
                        RANGE BETWEEN 59 PRECEDING AND 1 PRECEDING
                    ) AS prev_min59,
                    COUNT(active_close) OVER (
                        PARTITION BY security_id ORDER BY cal_idx
                        RANGE BETWEEN 251 PRECEDING AND CURRENT ROW
                    ) AS cnt252,
                    MAX(active_close) OVER (
                        PARTITION BY security_id ORDER BY cal_idx
                        RANGE BETWEEN 251 PRECEDING AND 1 PRECEDING
                    ) AS prev_max251
                FROM bars
            ),
            day_bar AS (
                SELECT security_id, close, volume
                FROM published_daily_bar
                WHERE adjustment = 'qfq' AND trade_date = ?
            )
            SELECT
                s.symbol,
                s.name,
                pi.industry_name AS pit_industry,
                s.industry AS ref_industry,
                CASE
                    WHEN pi.industry_name IS NOT NULL THEN 'security_industry_history(' || pi.history_mode || ')'
                    WHEN s.industry IS NOT NULL AND s.industry != '' THEN 'security_master(当前快照，仅参考不计入历史指标)'
                    ELSE '缺失'
                END AS industry_source,
                db.close AS day_close,
                db.volume AS day_volume,
                a.prev_close,
                a.cnt20,
                a.ma20,
                a.cnt60,
                a.ma60,
                a.prev_min59,
                a.cnt252,
                a.prev_max251
            FROM security_master s
            LEFT JOIN pit_ind pi ON pi.security_id = s.security_id AND pi.rn = 1
            LEFT JOIN day_bar db ON db.security_id = s.security_id
            LEFT JOIN active_seq a ON a.security_id = s.security_id AND a.trade_date = ?
            WHERE (s.list_date IS NULL OR s.list_date <= ?)
              AND (s.delist_date IS NULL OR s.delist_date >= ?)
            ORDER BY s.symbol
            """,
            [
                window_start,
                selected,
                selected,
                selected,
                selected,
                selected,
                window_start,
                selected,
                selected,
                selected,
                selected,
                selected,
            ],
        ).fetchall()
    else:
        # Calendar unverified: do NOT compute rolling windows or adjacent-day returns!
        detail_rows = conn.execute(
            """
            WITH pit_ind AS (
                SELECT
                    security_id,
                    industry_name,
                    history_mode,
                    ROW_NUMBER() OVER (
                        PARTITION BY security_id
                        ORDER BY
                            CASE WHEN history_mode = 'verified_history' THEN 0 ELSE 1 END,
                            effective_from DESC,
                            knowledge_time DESC
                    ) AS rn
                FROM security_industry_history
                WHERE effective_from <= ?
                  AND (effective_until IS NULL OR effective_until >= ?)
                  AND CAST(published_at AS DATE) <= ?
                  AND CAST(knowledge_time AS DATE) <= ?
            ),
            day_bar AS (
                SELECT security_id, close, volume
                FROM published_daily_bar
                WHERE adjustment = 'qfq' AND trade_date = ?
            )
            SELECT
                s.symbol,
                s.name,
                pi.industry_name AS pit_industry,
                s.industry AS ref_industry,
                CASE
                    WHEN pi.industry_name IS NOT NULL THEN 'security_industry_history(' || pi.history_mode || ')'
                    WHEN s.industry IS NOT NULL AND s.industry != '' THEN 'security_master(当前快照，仅参考不计入历史指标)'
                    ELSE '缺失'
                END AS industry_source,
                db.close AS day_close,
                db.volume AS day_volume,
                NULL AS prev_close,
                NULL AS cnt20,
                NULL AS ma20,
                NULL AS cnt60,
                NULL AS ma60,
                NULL AS prev_min59,
                NULL AS cnt252,
                NULL AS prev_max251
            FROM security_master s
            LEFT JOIN pit_ind pi ON pi.security_id = s.security_id AND pi.rn = 1
            LEFT JOIN day_bar db ON db.security_id = s.security_id
            WHERE (s.list_date IS NULL OR s.list_date <= ?)
              AND (s.delist_date IS NULL OR s.delist_date >= ?)
            ORDER BY s.symbol
            """,
            [selected, selected, selected, selected, selected, selected, selected],
        ).fetchall()

    target_count = len(detail_rows)
    excluded_reasons = dict(
        missing_quote=0,
        suspended=0,
        insufficient_ma20=0,
        insufficient_ma60=0,
        insufficient_hi252=0,
    )
    ind_changes: dict[str, list[float]] = defaultdict(list)
    samples = []
    pit_ind_count = 0
    master_ind_count = 0
    pit_member_count = 0
    excluded_no_pit_count = 0
    ma20_num = ma20_den = ma60_num = ma60_den = hi252_num = hi252_den = lo60_num = lo60_den = 0
    adv_num = adv_den = 0
    changes: list[float] = []

    for row in detail_rows:
        (
            sym,
            name,
            pit_ind,
            ref_ind,
            ind_src,
            day_close,
            day_vol,
            prev_close,
            cnt20,
            ma20,
            cnt60,
            ma60,
            prev_min59,
            cnt252,
            prev_max251,
        ) = row
        pit_ind = (pit_ind or "").strip() or None
        ref_ind = (ref_ind or "").strip() or None
        display_ind = pit_ind or ref_ind
        if pit_ind:
            pit_ind_count += 1
        elif ref_ind:
            master_ind_count += 1
        is_st = "ST" in str(name or "").upper()
        reasons = []
        # Historical suspension MUST come from that exact date's bar, NEVER current security_master.status!
        is_suspended = day_close is not None and (day_vol or 0) <= 0
        if is_suspended:
            excluded_reasons["suspended"] += 1
            reasons.append("停牌（已从均线/新高/新低/涨跌统计排除）")
            if include_samples:
                samples.append(
                    dict(
                        code=sym,
                        name=name or sym,
                        industry=display_ind,
                        reference_industry=ref_ind,
                        industry_in_history=bool(pit_ind),
                        industry_source=ind_src,
                        is_st=is_st,
                        trade_status="suspended",
                        change=None,
                        above_ma20=None,
                        above_ma60=None,
                        is_high252=None,
                        is_low60=None,
                        included=False,
                        exclude_reasons=reasons,
                    )
                )
            continue

        chg = None
        if day_close is None:
            excluded_reasons["missing_quote"] += 1
            reasons.append("缺当日行情")
        elif not calendar_verified:
            reasons.append("交易日历未验证连续性，已暂停涨跌幅与滚动窗口计算")
        elif prev_close and prev_close > 0:
            chg = (float(day_close) / float(prev_close) - 1.0) * 100.0
            adv_den += 1
            if chg > 0:
                adv_num += 1
            changes.append(chg)
            # P0-1: Historical industry breadth MUST use ONLY point-in-time `pit_ind`,
            # NEVER current `security_master.industry` (`ref_ind`)!
            if pit_ind:
                ind_changes[pit_ind].append(chg)
                pit_member_count += 1
            else:
                excluded_no_pit_count += 1
        else:
            reasons.append("缺上一连续交易日前收（无法计算涨跌幅）")

        above_ma20 = None
        if (
            calendar_verified
            and cnt20 is not None
            and cnt20 >= 20
            and ma20 is not None
            and day_close is not None
        ):
            ma20_den += 1
            above_ma20 = float(day_close) > float(ma20)
            if above_ma20:
                ma20_num += 1
        elif calendar_verified:
            excluded_reasons["insufficient_ma20"] += 1
            reasons.append("MA20 历史不足或窗口内存在缺口/停牌")

        above_ma60 = None
        is_low60 = None
        if (
            calendar_verified
            and cnt60 is not None
            and cnt60 >= 60
            and ma60 is not None
            and day_close is not None
        ):
            ma60_den += 1
            above_ma60 = float(day_close) > float(ma60)
            if above_ma60:
                ma60_num += 1
            if prev_min59 is not None:
                lo60_den += 1
                is_low60 = float(day_close) < float(prev_min59)
                if is_low60:
                    lo60_num += 1
        elif calendar_verified:
            excluded_reasons["insufficient_ma60"] += 1
            reasons.append("MA60/60日低点 历史不足或窗口内存在缺口/停牌")

        is_high252 = None
        if (
            calendar_verified
            and cnt252 is not None
            and cnt252 >= 252
            and prev_max251 is not None
            and day_close is not None
        ):
            hi252_den += 1
            is_high252 = float(day_close) > float(prev_max251)
            if is_high252:
                hi252_num += 1
        elif calendar_verified:
            excluded_reasons["insufficient_hi252"] += 1
            reasons.append("252日新高 历史不足或窗口内存在缺口/停牌")

        if include_samples:
            samples.append(
                dict(
                    code=sym,
                    name=name or sym,
                    industry=display_ind,
                    reference_industry=ref_ind,
                    industry_in_history=bool(pit_ind),
                    industry_source=ind_src,
                    is_st=is_st,
                    trade_status="trading" if day_close is not None else "unknown",
                    change=round(chg, 2) if chg is not None else None,
                    above_ma20=above_ma20,
                    above_ma60=above_ma60,
                    is_high252=is_high252,
                    is_low60=is_low60,
                    included=(not reasons),
                    exclude_reasons=reasons,
                )
            )

    ind_rows = []
    ind_up = 0
    for ind_name in sorted(ind_changes):
        vals = ind_changes[ind_name]
        avg = fmean(vals)
        is_up = avg > 0
        if is_up:
            ind_up += 1
        ind_rows.append(
            dict(
                industry=ind_name,
                member_count=len(vals),
                equal_weight_change=round(avg, 2),
                is_up=is_up,
            )
        )
    ind_rows.sort(key=lambda r: (-r["equal_weight_change"], r["industry"]))
    bchg = bench_map.get(selected)
    if bchg is not None:
        bench_status = "ok"
        bench_note = None
    elif not calendar_verified:
        bench_status = "unavailable"
        bench_note = "交易日历未验证连续性，基准涨跌幅已暂停输出。"
    elif bench_latest_date and bench_latest_date < selected:
        bench_status = "lagging"
        bench_note = (
            f"本地沪深300基准日线截至 {bench_latest_date}，所选交易日 {selected} 尚未同步。"
        )
    else:
        bench_status = "missing"
        bench_note = f"本地 benchmark_daily_bar 缺少 {selected} 的沪深300记录。"
    median_chg = round(float(median(changes)), 2) if changes else None
    ind_cov = _rate(pit_member_count, adv_den)
    ind_note = (
        f"历史行业（knowledge_time≤{selected}）{pit_ind_count} 只（纳入统计），主表当前快照 {master_ind_count} 只（仅参考，已排除出历史行业指标）"
        if (pit_ind_count or master_ind_count)
        else "本地 security_industry_history 与 security_master.industry 均为空（历史行业覆盖 0%）"
    )
    ma20_cov = _rate(ma20_den, target_count)
    ma60_cov = _rate(ma60_den, target_count)
    hi252_cov = _rate(hi252_den, target_count)
    lo60_cov = _rate(lo60_den, target_count)
    adv_cov = _rate(adv_den, target_count)
    ma20_cls = classify_breadth_coverage(ma20_cov, ma20_den, target_count)
    ma60_cls = classify_breadth_coverage(ma60_cov, ma60_den, target_count)
    hi252_cls = classify_breadth_coverage(hi252_cov, hi252_den, target_count)
    lo60_cls = classify_breadth_coverage(lo60_cov, lo60_den, target_count)
    adv_cls = classify_breadth_coverage(adv_cov, adv_den, target_count)
    current = dict(
        date=selected,
        price_basis="qfq",
        calendar_verified=calendar_verified,
        scope_note=(
            f"当日已上市未退市 A 股 {target_count} 只（按 list_date/delist_date 截断，停牌仅按当日 volume≤0 判定；{ind_note}；ST 标识按 security_master 当前名称标注）"
        ),
        industry_source_summary=ind_note,
        st_source_note="Schema v23 无独立历史名称表，ST 按 security_master.name 标注",
        target_count=target_count,
        coverage=ma20_cov,
        coverage_status=ma20_cls["status"],
        coverage_label=ma20_cls["label"],
        coverage_sufficient=ma20_cls["sufficient"],
        coverage_note=ma20_cls["note"],
        benchmark_change=round(bchg, 2) if bchg is not None else None,
        benchmark_status=bench_status,
        benchmark_latest_date=bench_latest_date,
        benchmark_note=bench_note,
        median_change=median_chg,
        index_up_median_down=bool(
            bchg is not None and median_chg is not None and bchg > 0 and median_chg < 0
        ),
        ma20=dict(
            numerator=ma20_num,
            denominator=ma20_den,
            rate=_rate(ma20_num, ma20_den),
            coverage=ma20_cov,
            coverage_status=ma20_cls["status"],
            coverage_label=ma20_cls["label"],
        ),
        ma60=dict(
            numerator=ma60_num,
            denominator=ma60_den,
            rate=_rate(ma60_num, ma60_den),
            coverage=ma60_cov,
            coverage_status=ma60_cls["status"],
            coverage_label=ma60_cls["label"],
        ),
        high252=dict(
            count=hi252_num,
            denominator=hi252_den,
            rate=_rate(hi252_num, hi252_den),
            coverage=hi252_cov,
            coverage_status=hi252_cls["status"],
            coverage_label=hi252_cls["label"],
        ),
        low60=dict(
            count=lo60_num,
            denominator=lo60_den,
            rate=_rate(lo60_num, lo60_den),
            coverage=lo60_cov,
            coverage_status=lo60_cls["status"],
            coverage_label=lo60_cls["label"],
        ),
        advance=dict(
            numerator=adv_num,
            denominator=adv_den,
            rate=_rate(adv_num, adv_den),
            coverage=adv_cov,
            coverage_status=adv_cls["status"],
            coverage_label=adv_cls["label"],
        ),
        industry_breadth=dict(
            up_count=ind_up,
            total_count=len(ind_rows),
            rate=_rate(ind_up, len(ind_rows)),
            pit_member_count=pit_member_count,
            excluded_no_pit_count=excluded_no_pit_count,
            coverage=ind_cov,
            rows=ind_rows,
        ),
        excluded_reasons=excluded_reasons,
        samples=samples,
    )
    return history, current
