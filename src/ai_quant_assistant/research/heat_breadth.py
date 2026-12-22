"""Pure market breadth calculator (MA20/MA60, 252d high / 60d low, median & industry breadth).

Strictly uses closes on or before `day` with zero gap filling and independent denominators.
"""

from __future__ import annotations

from collections import defaultdict
from statistics import fmean, median


def _rate(num: int, den: int) -> float | None:
    if den <= 0:
        return None
    return round(100.0 * num / den, 1)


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

    Each item in `universe` has:
      code, name, industry (optional), change (optional), trade_status (optional), is_st (optional).
    `close_series[code]` holds aligned trailing closes ending at `day` (index -1 == day).
    Missing sessions/suspensions inside the window MUST be `None`.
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
        missing_quote=0, suspended=0, insufficient_ma20=0, insufficient_ma60=0, insufficient_hi252=0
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
            reasons.append("停牌")
        elif chg is None:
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

    return dict(
        date=day,
        price_basis=price_basis,
        scope_note=scope_note,
        target_count=target_count,
        benchmark_change=round(float(benchmark_change), 2)
        if benchmark_change is not None
        else None,
        median_change=median_chg,
        index_up_median_down=bool(index_up_median_down),
        ma20=dict(
            numerator=ma20_num,
            denominator=ma20_den,
            rate=_rate(ma20_num, ma20_den),
            coverage=_rate(ma20_den, target_count),
        ),
        ma60=dict(
            numerator=ma60_num,
            denominator=ma60_den,
            rate=_rate(ma60_num, ma60_den),
            coverage=_rate(ma60_den, target_count),
        ),
        high252=dict(
            count=hi252_num,
            denominator=hi252_den,
            rate=_rate(hi252_num, hi252_den),
            coverage=_rate(hi252_den, target_count),
        ),
        low60=dict(
            count=lo60_num,
            denominator=lo60_den,
            rate=_rate(lo60_num, lo60_den),
            coverage=_rate(lo60_den, target_count),
        ),
        advance=dict(
            numerator=adv_num,
            denominator=adv_den,
            rate=_rate(adv_num, adv_den),
            coverage=_rate(adv_den, target_count),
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
