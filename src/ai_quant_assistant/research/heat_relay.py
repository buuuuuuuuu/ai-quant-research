"""Pure short-term relay, ladder, fate breakdown, loss effect, and seal-quality rules.

All calculations are strictly backward-looking on adjacent trading days P (previous) and T (today).
Missing pools or unmatched stocks are never treated as zero return or silently dropped from denominators.
Cross-pool conflicts (up/zb/down overlap) pause rate output for affected buckets and preserve evidence.
"""

from __future__ import annotations

from collections import defaultdict
from statistics import fmean, median


def _bucket_prev(lbc: int | None) -> str | None:
    if lbc is None or lbc < 1:
        return None
    if lbc == 1:
        return "one_to_two"
    if lbc == 2:
        return "two_to_three"
    return "high_promotion"


def _rate(num: int, den: int) -> float | None:
    if den <= 0:
        return None
    return round(100.0 * num / den, 1)


def _seal_slot(fbt: str | None) -> str:
    if not fbt or len(fbt) < 5:
        return "未知"
    hhmm = fbt[:5]
    if hhmm <= "09:30":
        return "集合竞价/开盘"
    if hhmm <= "10:00":
        return "09:31–10:00"
    if hhmm <= "11:30":
        return "10:01–11:30"
    if hhmm <= "14:00":
        return "13:01–14:00"
    return "尾盘 14:01–15:00"


def _group_returns(codes: set[str] | None, stocks_t: dict[str, dict], *, label: str) -> dict:
    """Compute mean, median, >0%, <=-5% using ONLY valid matched quotes."""
    if codes is None:
        return dict(
            label=label,
            target_count=None,
            valid_count=None,
            mean=None,
            median=None,
            up_count=None,
            up_rate=None,
            down5_count=None,
            down5_rate=None,
            reason="昨日对应池缺失",
        )
    target = len(codes)
    if target == 0:
        return dict(
            label=label,
            target_count=0,
            valid_count=0,
            mean=None,
            median=None,
            up_count=0,
            up_rate=None,
            down5_count=0,
            down5_rate=None,
            reason="昨日该组为空（分母为 0）",
        )
    vals = []
    for c in sorted(codes):
        s = stocks_t.get(c)
        if s is not None and s.get("change") is not None:
            vals.append(float(s["change"]))
    valid = len(vals)
    if valid == 0:
        return dict(
            label=label,
            target_count=target,
            valid_count=0,
            mean=None,
            median=None,
            up_count=0,
            up_rate=None,
            down5_count=0,
            down5_rate=None,
            reason="当日无有效匹配行情（不按零收益处理）",
        )
    up_n = sum(1 for v in vals if v > 0)
    down5_n = sum(1 for v in vals if v <= -5.0)
    return dict(
        label=label,
        target_count=target,
        valid_count=valid,
        mean=round(fmean(vals), 2),
        median=round(float(median(vals)), 2),
        up_count=up_n,
        up_rate=_rate(up_n, valid),
        down5_count=down5_n,
        down5_rate=_rate(down5_n, valid),
        reason=None
        if valid == target
        else f"有 {target - valid} 只股票缺少当日有效行情，未计入均值",
    )


def _detect_pool_conflicts(
    up: dict | None,
    zb: dict | None,
    down: set[str] | None,
    explicit: dict[str, list[str]] | None = None,
) -> dict[str, list[str]]:
    """Detect stocks appearing in multiple mutually-exclusive pools (up/zb/down)."""
    conflicts: dict[str, list[str]] = defaultdict(list)
    if explicit:
        for code, flags in explicit.items():
            conflicts[code].extend(flags)
    up_s = set(up.keys()) if up is not None else set()
    zb_s = set(zb.keys()) if zb is not None else set()
    dn_s = set(down) if down is not None else set()
    for c in sorted(up_s & zb_s):
        if "up_and_zb" not in conflicts[c]:
            conflicts[c].append("up_and_zb")
    for c in sorted(up_s & dn_s):
        if "up_and_down" not in conflicts[c]:
            conflicts[c].append("up_and_down")
    for c in sorted(zb_s & dn_s):
        if "zb_and_down" not in conflicts[c]:
            conflicts[c].append("zb_and_down")
    return dict(conflicts)


def _detect_yzt_anomalies(
    prev_day: str | None,
    prev: dict | None,
    prev_prev: dict | None,
) -> dict[str, list[str]]:
    """Detect generic unverified carry-over / quote-anomaly records in yesterday's limit-up pool.

    Never hardcodes stock codes. Flags a stock as anomalous when it is in `prev['up']` and BOTH:
      1) absent from non-empty `prev['stocks']` (`absent_in_prev_quotes`), AND
      2) either has sentinel seal time `00:00:00` (`zero_seal_time`) or stalled consecutive
         board count matching `prev_prev['up'][code]` (`prev_lbc_stalled`).
    """
    anomalies: dict[str, list[str]] = {}
    if not prev or prev.get("up") is None:
        return anomalies
    up_p = prev["up"]
    stocks_p = prev.get("stocks") or {}
    up_meta_p = prev.get("up_meta") or {}
    up_pp = (prev_prev or {}).get("up") or {}
    has_prev_quotes = len(stocks_p) > 0
    for code, p_lbc in sorted(up_p.items()):
        flags: list[str] = []
        absent_prev = has_prev_quotes and code not in stocks_p
        if absent_prev:
            flags.append("absent_in_prev_quotes")
        meta = up_meta_p.get(code) or {}
        fbt = meta.get("fbt")
        lbt = meta.get("lbt")
        if fbt == "00:00:00" and (not lbt or lbt == "00:00:00"):
            flags.append("zero_seal_time")
        pp_lbc = up_pp.get(code)
        if pp_lbc is not None and p_lbc is not None and int(p_lbc) == int(pp_lbc):
            flags.append(f"prev_lbc_stalled_{pp_lbc}_to_{p_lbc}")
        if absent_prev and (
            "zero_seal_time" in flags or any(f.startswith("prev_lbc_stalled_") for f in flags)
        ):
            anomalies[code] = flags
    return anomalies


def compute_relay(
    day: str,
    prev_day: str | None,
    today: dict | None,
    prev: dict | None,
    prev_prev: dict | None = None,
) -> dict:
    """Compute Phase-07 short-term relay metrics for trading day `day` given `prev_day`."""
    today = today or {}
    stocks_t = today.get("stocks") or {}
    up_t = today.get("up")
    up_meta_t = today.get("up_meta") or {}
    zb_t = today.get("zb")
    down_t = (
        set(today["down"].keys())
        if isinstance(today.get("down"), dict)
        else (set(today["down"]) if today["down"] is not None else None)
    )
    up_p = prev.get("up") if prev else None
    zb_p = prev.get("zb") if prev else None
    down_p = (
        (set(prev["down"].keys()) if isinstance(prev.get("down"), dict) else set(prev["down"]))
        if (prev and prev.get("down") is not None)
        else None
    )

    conflicts_t = _detect_pool_conflicts(up_t, zb_t, down_t, today.get("conflicts"))
    conflicts_p = _detect_pool_conflicts(up_p, zb_p, down_p, (prev or {}).get("conflicts"))
    yzt_anomalies = _detect_yzt_anomalies(prev_day, prev, prev_prev)
    anomaly_evidence = [
        dict(
            day=prev_day or "",
            code=c,
            name=(stocks_t.get(c) or {}).get("name")
            or (((prev or {}).get("stocks") or {}).get(c) or {}).get("name")
            or c,
            prev_lbc=(up_p or {}).get(c),
            today_change=(stocks_t.get(c) or {}).get("change"),
            flags=flags,
            reason="昨日涨停池记录缺少昨日成交行情，且存在异常封板时间或连板数未递增",
        )
        for c, flags in sorted(yzt_anomalies.items())
    ]
    conflict_evidence = [
        dict(day=day, code=c, name=(stocks_t.get(c) or {}).get("name") or c, flags=flags)
        for c, flags in sorted(conflicts_t.items())
    ] + [
        dict(
            day=prev_day or "",
            code=c,
            name=((prev or {}).get("stocks") or {}).get(c, {}).get("name") or c,
            flags=flags,
        )
        for c, flags in sorted(conflicts_p.items())
    ]

    # 1. Limit-up ladder on T (exclude conflicting stocks from clean promoted counts).
    ladder = []
    broken_names = []
    max_height = 0
    if up_t is not None:
        by_height: dict[int, list[dict]] = defaultdict(list)
        for code, lbc in sorted(up_t.items()):
            if lbc is None or lbc < 1:
                continue
            max_height = max(max_height, int(lbc))
            meta = up_meta_t.get(code) or {}
            stock = stocks_t.get(code) or {}
            p_lbc = up_p.get(code) if up_p is not None else None
            if code in conflicts_t or code in conflicts_p or code in yzt_anomalies:
                tag = "口径冲突"
            elif up_p is not None:
                tag = (
                    "晋级"
                    if (p_lbc is not None and lbc == p_lbc + 1)
                    else ("新进" if lbc == 1 else "口径冲突")
                )
            else:
                tag = "首板" if lbc == 1 else f"{lbc}板"
            by_height[int(lbc)].append(
                dict(
                    code=code,
                    name=stock.get("name") or code,
                    lbc=int(lbc),
                    prev_lbc=p_lbc,
                    change=stock.get("change"),
                    fbt=meta.get("fbt"),
                    lbt=meta.get("lbt"),
                    open_count=meta.get("open_count", meta.get("zbc")),
                    seal_amount=meta.get("seal_amount"),
                    seal_unit=meta.get("seal_unit")
                    or ("元" if meta.get("seal_amount") is not None else None),
                    tag=tag,
                )
            )
        for h in range(max_height, 0, -1):
            items = sorted(by_height.get(h, []), key=lambda x: (x["fbt"] or "99:99:99", x["code"]))
            ladder.append(
                dict(
                    height=h,
                    label=f"{h} 板" if h > 1 else "首板",
                    count=len(items),
                    gap=(len(items) == 0),
                    stocks=items,
                )
            )

    # 2. Promotion rates & yesterday's fate breakdown (strictly excludes conflicts from success!).
    promotion_keys = ("one_to_two", "two_to_three", "high_promotion")
    promotion_labels = {
        "one_to_two": "一进二",
        "two_to_three": "二进三",
        "high_promotion": "高位晋级（3板+）",
    }
    promotions = {}
    fates = []
    fate_counts = dict(
        promoted=0,
        broken=0,
        limit_down=0,
        normal=0,
        suspended=0,
        unknown=0,
        conflict=0,
    )
    can_compare = prev_day is not None and up_p is not None and up_t is not None
    if not can_compare:
        reason = "缺少相邻上一交易日或涨停池，不可计算"
        for k in promotion_keys:
            promotions[k] = dict(
                label=promotion_labels[k],
                numerator=None,
                denominator=None,
                rate=None,
                reason=reason,
                conflicts=0,
            )
    else:
        buckets: dict[str, list[str]] = {k: [] for k in promotion_keys}
        promoted_set: dict[str, set[str]] = {k: set() for k in promotion_keys}
        conflict_set: dict[str, set[str]] = {k: set() for k in promotion_keys}
        # Include any stock from prev up_p OR prev conflicts that had a recorded up lbc.
        prev_codes = sorted(set(up_p.keys()))
        for code in prev_codes:
            p_lbc = up_p.get(code)
            b = _bucket_prev(p_lbc)
            if not b:
                continue
            buckets[b].append(code)
            stock = stocks_t.get(code)
            t_lbc = up_t.get(code)
            in_zb = zb_t is not None and code in zb_t
            in_dt = down_t is not None and code in down_t
            c_flags = list(conflicts_t.get(code) or []) + list(conflicts_p.get(code) or [])
            a_flags = list(yzt_anomalies.get(code) or [])
            all_flags = sorted(set(c_flags + a_flags))
            conflict = bool(all_flags)
            if conflict:
                conflict_set[b].add(code)
                fate = "口径冲突" if c_flags else "结转异常"
                fate_counts["conflict"] += 1
            elif t_lbc is not None:
                if t_lbc == p_lbc + 1 and not in_zb and not in_dt:
                    promoted_set[b].add(code)
                    fate = "继续涨停"
                    fate_counts["promoted"] += 1
                else:
                    conflict = True
                    conflict_set[b].add(code)
                    fate = "口径冲突"
                    fate_counts["conflict"] += 1
                    if t_lbc != p_lbc + 1:
                        all_flags = sorted(set(all_flags + [f"lbc_{p_lbc}_to_{t_lbc}"]))
            elif in_zb and in_dt:
                conflict = True
                conflict_set[b].add(code)
                fate = "口径冲突"
                fate_counts["conflict"] += 1
                all_flags = sorted(set(all_flags + ["zb_and_down"]))
            elif in_zb:
                fate = "炸板未封"
                fate_counts["broken"] += 1
            elif in_dt:
                fate = "跌停"
                fate_counts["limit_down"] += 1
            elif stock is not None:
                if stock.get("trade_status") == "suspended":
                    fate = "停牌"
                    fate_counts["suspended"] += 1
                else:
                    fate = "其他正常交易"
                    fate_counts["normal"] += 1
            else:
                fate = "未知"
                fate_counts["unknown"] += 1
            if fate != "继续涨停":
                broken_names.append(
                    dict(
                        code=code, name=(stock or {}).get("name") or code, prev_lbc=p_lbc, fate=fate
                    )
                )
            fates.append(
                dict(
                    code=code,
                    name=(stock or {}).get("name") or code,
                    prev_lbc=p_lbc,
                    bucket=b,
                    today_lbc=t_lbc,
                    change=(stock or {}).get("change"),
                    fate=fate,
                    conflict=conflict,
                    conflict_flags=all_flags,
                )
            )
        for k in promotion_keys:
            den = len(buckets[k])
            num = len(promoted_set[k])
            conflicts = len(conflict_set[k])
            if den == 0:
                promotions[k] = dict(
                    label=promotion_labels[k],
                    numerator=0,
                    denominator=0,
                    rate=None,
                    reason="昨日该档无样本（分母为 0）",
                    conflicts=conflicts,
                )
            elif conflicts > 0:
                promotions[k] = dict(
                    label=promotion_labels[k],
                    numerator=num,
                    denominator=den,
                    rate=None,
                    reason=f"存在 {conflicts} 只跨池、连板口径冲突或异常结转样本，暂停输出确定比例",
                    conflicts=conflicts,
                )
            else:
                promotions[k] = dict(
                    label=promotion_labels[k],
                    numerator=num,
                    denominator=den,
                    rate=_rate(num, den),
                    reason=None,
                    conflicts=0,
                )

    # 3. Yesterday grouped return & loss effect statistics (strictly valid values only).
    y_first = {c for c, v in up_p.items() if v == 1} if up_p is not None else None
    y_multi = {c for c, v in up_p.items() if v >= 2} if up_p is not None else None
    y_all = set(up_p.keys()) if up_p is not None else None
    y_zb = set(zb_p.keys()) if zb_p is not None else None
    y_all_grp = _group_returns(y_all, stocks_t, label="昨日全部涨停")
    if y_all is not None and yzt_anomalies:
        clean_all = y_all - set(yzt_anomalies.keys())
        clean_grp = _group_returns(clean_all, stocks_t, label="昨日全部涨停（可比口径）")
        y_all_grp.update(
            raw_target_count=y_all_grp["target_count"],
            raw_valid_count=y_all_grp["valid_count"],
            raw_mean=y_all_grp["mean"],
            raw_median=y_all_grp["median"],
            comparable_target_count=clean_grp["target_count"],
            comparable_valid_count=clean_grp["valid_count"],
            comparable_mean=clean_grp["mean"],
            comparable_median=clean_grp["median"],
            comparable_up_count=clean_grp["up_count"],
            comparable_up_rate=clean_grp["up_rate"],
            comparable_down5_count=clean_grp["down5_count"],
            comparable_down5_rate=clean_grp["down5_rate"],
            excluded_anomalies=anomaly_evidence,
            discrepancy_note=(
                f"检测到 {len(yzt_anomalies)} 只昨日涨停异常/缺行情结转样本"
                f"（原始池 {y_all_grp['valid_count']} 家均值 {y_all_grp['mean']:+.2f}%；"
                f"剔除异常后可比口径 {clean_grp['valid_count']} 家均值 {clean_grp['mean']:+.2f}%）。"
                if (y_all_grp["mean"] is not None and clean_grp["mean"] is not None)
                else f"检测到 {len(yzt_anomalies)} 只昨日涨停异常/缺行情结转样本。"
            ),
        )
    else:
        y_all_grp.update(
            raw_target_count=y_all_grp["target_count"],
            raw_valid_count=y_all_grp["valid_count"],
            raw_mean=y_all_grp["mean"],
            raw_median=y_all_grp["median"],
            comparable_target_count=y_all_grp["target_count"],
            comparable_valid_count=y_all_grp["valid_count"],
            comparable_mean=y_all_grp["mean"],
            comparable_median=y_all_grp["median"],
            excluded_anomalies=[],
            discrepancy_note=None,
        )
    groups = [
        y_all_grp,
        _group_returns(y_first, stocks_t, label="昨日首板"),
        _group_returns(y_multi, stocks_t, label="昨日连板"),
        _group_returns(y_zb, stocks_t, label="昨日炸板"),
        _group_returns(down_p, stocks_t, label="昨日跌停"),
    ]
    if down_p is not None and down_t is not None and len(down_p) > 0:
        dt_cont_num = len(down_p & down_t)
        dt_cont_den = len(down_p)
        dt_cont_rate = _rate(dt_cont_num, dt_cont_den)
    else:
        dt_cont_num = dt_cont_den = dt_cont_rate = None

    # 4. Seal quality breakdown (no invented composite score!).
    slots: dict[str, int] = defaultdict(int)
    open_buckets: dict[str, int] = {"0次": 0, "1次": 0, "2次+": 0, "未知": 0}
    known_open = resealed = 0
    seals = []
    if up_t is not None:
        for code in up_t:
            m = up_meta_t.get(code) or {}
            slots[_seal_slot(m.get("fbt"))] += 1
            oc = m.get("open_count", m.get("zbc"))
            if oc is None:
                open_buckets["未知"] += 1
            else:
                known_open += 1
                if oc == 0:
                    open_buckets["0次"] += 1
                elif oc == 1:
                    open_buckets["1次"] += 1
                    resealed += 1
                else:
                    open_buckets["2次+"] += 1
                    resealed += 1
            if m.get("seal_amount") is not None:
                seals.append(float(m["seal_amount"]))
    seal_quality = dict(
        total_limit_up=len(up_t) if up_t is not None else None,
        known_open_count=known_open if up_t is not None else None,
        resealed_count=resealed if up_t is not None else None,
        reseal_rate=_rate(resealed, known_open) if up_t is not None else None,
        seal_slots=[dict(slot=k, count=v) for k, v in slots.items()],
        open_buckets=[dict(bucket=k, count=v) for k, v in open_buckets.items()],
        seal_amount_count=len(seals),
        seal_amount_median=round(float(median(seals)), 2) if seals else None,
        seal_amount_sum=round(sum(seals), 2) if seals else None,
        seal_unit="元",
    )

    return dict(
        date=day,
        prev_date=prev_day,
        can_compare=can_compare,
        max_height=max_height if up_t is not None else None,
        promotions=promotions,
        ladder=ladder,
        broken_from_yesterday=broken_names,
        fates=fates,
        fate_counts=fate_counts,
        conflict_evidence=conflict_evidence,
        anomaly_evidence=anomaly_evidence,
        groups=groups,
        yesterday_zt_summary=y_all_grp,
        limit_down_continuation=dict(
            numerator=dt_cont_num,
            denominator=dt_cont_den,
            rate=dt_cont_rate,
        ),
        seal_quality=seal_quality,
    )
