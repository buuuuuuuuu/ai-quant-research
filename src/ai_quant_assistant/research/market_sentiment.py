"""Phase-1 market sentiment, full board heat ranking, and member role rules.

All calculations are pure functions on end-of-day snapshots and prior snapshots.
Missing inputs are excluded from denominators rather than filled with zero.
"""

from decimal import ROUND_HALF_UP, Decimal
from statistics import fmean

# Common Eastmoney non-theme statistical / index-constituent concept boards.
STATISTICAL_CONCEPTS = frozenset(
    {
        "昨日涨停",
        "昨日连板",
        "昨日触板",
        "昨日涨停_含一字",
        "昨日首板",
        "昨日连板_含一字",
        "融资融券",
        "转融券标的",
        "深股通",
        "沪股通",
        "MSCI中国",
        "富时罗素",
        "标普概念",
        "标普道琼斯A股",
        "证金持股",
        "HS300_",
        "上证50_",
        "上证180_",
        "上证380",
        "中证500",
        "中证1000",
        "深证100R",
        "创业板综",
        "科创50",
        "央视50_",
        "基金重仓",
        "社保重仓",
        "QFII重仓",
        "机构重仓",
        "百元股",
        "微盘股",
        "破净股",
        "高价股",
        "低价股",
        "亏损股",
        "扭亏为盈",
        "预盈预增",
        "预亏预减",
        "GDR",
        "AH股",
        "AB股",
        "B股",
        "含可转债",
        "注册制次新股",
        "次新股",
        "新股与次新股",
        "ST股",
        "内参股",
        "送转预期",
        "高送转",
        "股权激励",
        "回购增持",
        "超跌股",
        "强势股",
    }
)

BOARD_WEIGHTS = (30, 30, 25, 15)
BOARD_NAMES = ("交易活跃度", "相对市场强度", "板块联动性", "换手活跃")

SENTIMENT_WEIGHTS = (25, 20, 15, 20, 10, 10)
SENTIMENT_NAMES = (
    "上涨占比",
    "涨跌停对比",
    "封板率",
    "昨日涨停今日表现",
    "连板高度",
    "成交额放量",
)

QUADRANT_LABELS = {
    "leading": "领涨热点",
    "distribution": "抛压热点",
    "resilient": "冷门抗跌",
    "weak": "冷门弱势",
}

ROLE_LABELS = {
    "leader": "龙头",
    "core": "中军",
    "follower": "跟风",
    "laggard": "掉队",
}


def is_statistical_concept(name: str) -> bool:
    """Identify Eastmoney index/statistical concept labels that are not themes."""
    clean = (name or "").strip()
    if clean in STATISTICAL_CONCEPTS:
        return True
    if clean.startswith("昨日") or clean.endswith("_"):
        return True
    return False


def weighted_score(names, weights, values, reasons, *, min_weight=60, required_indices=()):
    """Round to hundredths with residual cent apportionment; skip missing components."""
    valid = [i for i, v in enumerate(values) if v is not None]
    weight = sum(weights[i] for i in valid)
    parts = []
    for name, w, value, reason in zip(names, weights, values, reasons, strict=True):
        raw = None if value is None else round(max(0.0, min(100.0, float(value))), 2)
        parts.append(dict(name=name, weight=w, raw=raw, points=None, reason=reason))
    if weight < min_weight or any(idx not in valid for idx in required_indices):
        return None, parts, weight
    exact = {i: Decimal(str(parts[i]["raw"])) * weights[i] * 100 / weight for i in valid}
    cents = {i: int(v) for i, v in exact.items()}
    total = int(sum(exact.values()).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    order = sorted(valid, key=lambda i: exact[i] - cents[i], reverse=True)
    for i in order[: total - sum(cents.values())]:
        cents[i] += 1
    for i in valid:
        parts[i]["points"] = cents[i] / 100
    return total / 100, parts, weight


def board_key(kind: str, code: str, name: str) -> str:
    """Match v1 heat keys: industry uses 'i:<name>', concept uses BK code."""
    return f"i:{name}" if kind == "industry" else code


def _quadrant(score_val, excess):
    if score_val is None or excess is None:
        return None
    if score_val >= 50:
        return "leading" if excess >= 0 else "distribution"
    return "resilient" if excess >= 0 else "weak"


def compute_boards(
    board_quotes,
    benchmark,
    past_boards,
    *,
    detail_keys=None,
    extra_members=None,
):
    """Compute lightweight heat scores, delta5, top-10 streak, and quadrant for all boards.

    `past_boards` holds up to 20 earlier days, oldest first. Each entry maps board key
    to a dict with optional keys: amount, turnover, score, top10.
    """
    detail_keys = set(detail_keys or ())
    extra_members = extra_members or {}
    history = past_boards[-20:]
    rows = []

    for item in board_quotes:
        kind = item["kind"]
        code = item["code"]
        name = item["name"]
        key = board_key(kind, code, name)
        change = item.get("change")
        amount = item.get("amount")
        turnover = item.get("turnover")
        adv = item.get("adv")
        dec = item.get("dec")
        count = (adv + dec) if (adv is not None and dec is not None) else item.get("count")
        excess = round(change - benchmark, 6) if change is not None else None
        is_stat = kind == "concept" and is_statistical_concept(name)

        earlier = [day[key] for day in history if key in day]
        prev_amounts = [d["amount"] for d in earlier if d.get("amount") and d["amount"] > 0]
        if amount is not None and amount > 0 and prev_amounts:
            avg_amt = fmean(prev_amounts)
            ratio = amount / avg_amt
            activity = 50.0 * ratio
            activity_note = (
                f"成交 {amount:,.0f} 元，前 {len(prev_amounts)} 次均额 {avg_amt:,.0f} 元，"
                f"放量 {ratio:.3f} 倍。倍数 × 50。"
            )
        else:
            activity = None
            activity_note = (
                f"成交 {amount:,.0f} 元。缺少此前快照，无法比较。"
                if amount is not None
                else "缺少当日成交额。"
            )

        if excess is not None:
            strength = 50.0 + 10.0 * excess
            strength_note = (
                f"涨跌 {change:+.3f}%，沪深300 {benchmark:+.3f}%，"
                f"相差 {excess:+.3f} 个百分点。50 加上差值的 10 倍。"
            )
        else:
            strength = None
            strength_note = "缺少板块涨跌幅。"

        if adv is not None and dec is not None and (adv + dec) > 0:
            breadth = 100.0 * adv / (adv + dec)
            breadth_note = f"上涨 {adv} 家，下跌 {dec} 家。上涨 ÷（上涨 + 下跌）× 100。"
        else:
            breadth = None
            breadth_note = "缺少上涨/下跌家数。"

        prev_turnovers = [d["turnover"] for d in earlier if d.get("turnover") and d["turnover"] > 0]
        if turnover is not None and turnover > 0 and prev_turnovers:
            avg_turn = fmean(prev_turnovers)
            turn_ratio = turnover / avg_turn
            turn_score = 50.0 * turn_ratio
            turn_note = (
                f"换手 {turnover:.2f}%，前 {len(prev_turnovers)} 次均换手 {avg_turn:.2f}%，"
                f"比值 {turn_ratio:.3f} 倍。倍数 × 50。"
            )
        else:
            turn_score = None
            turn_note = (
                f"换手 {turnover:.2f}%。缺少此前快照，无法比较。"
                if turnover is not None
                else "缺少当日换手率。"
            )

        total, parts, weight = weighted_score(
            BOARD_NAMES,
            BOARD_WEIGHTS,
            (activity, strength, breadth, turn_score),
            (activity_note, strength_note, breadth_note, turn_note),
            min_weight=40,
            required_indices=(1,),
        )

        prev_scores = [
            d[key]["score"] for d in history[-5:] if key in d and d[key].get("score") is not None
        ]
        delta5 = (
            round(total - fmean(prev_scores), 2)
            if total is not None and len(prev_scores) >= 2
            else None
        )
        members = extra_members.get(code) if kind == "concept" else None
        rows.append(
            dict(
                key=key,
                kind=kind,
                code=code,
                name=name,
                score=total,
                weight=weight,
                amount=amount,
                change=round(change, 4) if change is not None else None,
                excess=excess,
                turnover=round(turnover, 4) if turnover is not None else None,
                adv=adv,
                dec=dec,
                count=count,
                is_stat=is_stat,
                quadrant=_quadrant(total, excess),
                delta5=delta5,
                streak=0,
                has_detail=key in detail_keys or bool(members),
                leader_name=item.get("leader_name"),
                leader_code=item.get("leader_code"),
                leader_change=item.get("leader_change"),
                parts=parts,
                members=members or [],
            )
        )

    # Mark top-10 of today per kind (excluding statistical concepts) and count 5-day streak.
    for kind in ("industry", "concept"):
        candidates = [
            r
            for r in rows
            if r["kind"] == kind
            and r["score"] is not None
            and not (kind == "concept" and r["is_stat"])
        ]
        candidates.sort(key=lambda r: (-r["score"], -(r["amount"] or 0), r["key"]))
        today_top10 = {r["key"] for r in candidates[:10]}
        for r in rows:
            if r["kind"] != kind:
                continue
            prev_hits = sum(1 for d in history[-4:] if d.get(r["key"], {}).get("top10"))
            r["top10"] = r["key"] in today_top10
            r["streak"] = prev_hits + (1 if r["top10"] else 0)

    return rows


def pick_extra_concepts(concept_quotes, benchmark, *, hot_n=30, cold_n=10):
    """Select non-statistical concepts for member fetching: hot top-N and cold bottom-N."""
    scored = compute_boards(concept_quotes, benchmark, [])
    eligible = [r for r in scored if not r["is_stat"] and r["score"] is not None]
    eligible.sort(key=lambda r: (-r["score"], -(r["amount"] or 0), r["key"]))
    hot = [r["code"] for r in eligible[:hot_n]]
    cold_pool = [r for r in eligible if r["count"] is None or r["count"] >= 10]
    cold = [r["code"] for r in cold_pool[-cold_n:]]
    seen = set()
    ordered = []
    for code in hot + cold:
        if code not in seen:
            seen.add(code)
            ordered.append(code)
    return ordered


def _sentiment_summary(money_score):
    if money_score is None:
        return "有效指标权重不足 60%，暂不给出赚钱效应分。"
    if money_score >= 70:
        return f"赚钱效应偏强（{money_score:.2f}）：多数个股上涨且连板承接较好，留意高位分歧。"
    if money_score >= 50:
        return f"赚钱效应中性偏暖（{money_score:.2f}）：市场存在局部机会，板块轮动为主。"
    if money_score >= 30:
        return f"赚钱效应偏弱（{money_score:.2f}）：亏钱效应显现，追高难度较大。"
    return f"赚钱效应冰点（{money_score:.2f}）：下跌家数占优，接力承接偏弱。"


def compute_sentiment(snapshot, past_market):
    """Compute Phase-1 Money Effect Score (0-100) from end-of-day snapshot.

    `past_market` holds up to 20 earlier market-level dicts containing `amount`.
    """
    stocks = snapshot.get("stocks") or {}
    if "adv" in snapshot and "dec" in snapshot and not stocks:
        adv, dec = snapshot["adv"], snapshot["dec"]
        total_amount = snapshot.get("amount")
    else:
        adv = sum(s["change"] > 0 for s in stocks.values())
        dec = sum(s["change"] < 0 for s in stocks.values())
        total_amount = (
            sum(s["amount"] for s in stocks.values()) if stocks else snapshot.get("amount")
        )

    up = snapshot.get("up")
    down = snapshot.get("down")
    zb = snapshot.get("zb")
    yesterday_zt = snapshot.get("yesterday_zt")

    up_count = len(up) if up is not None else snapshot.get("up_count")
    down_count = len(down) if down is not None else snapshot.get("down_count")
    zb_count = len(zb) if zb is not None else snapshot.get("zb_count")

    # 1. Adv / (Adv + Dec)
    if adv is not None and dec is not None and (adv + dec) > 0:
        adv_raw = 100.0 * adv / (adv + dec)
        adv_note = f"上涨 {adv} 家，下跌 {dec} 家。上涨 ÷（上涨 + 下跌）× 100。"
    else:
        adv_raw = None
        adv_note = "缺少上涨/下跌家数，未计分。"

    # 2. Limit-up / (Limit-up + Limit-down)
    if up_count is not None and down_count is not None:
        if up_count + down_count > 0:
            ud_raw = 100.0 * up_count / (up_count + down_count)
            ud_note = f"涨停池 {up_count} 家，跌停池 {down_count} 家。涨停 ÷（涨停 + 跌停）× 100。"
        else:
            ud_raw = 50.0
            ud_note = "当日涨跌停均为 0 家，计中性 50 分。"
    else:
        ud_raw = None
        ud_note = "缺少涨停或跌停池，未计分。"

    # 3. Seal rate: Limit-up / (Limit-up + Broken-limit)
    seal_rate = None
    if up_count is not None and zb_count is not None:
        if up_count + zb_count > 0:
            seal_rate = round(100.0 * up_count / (up_count + zb_count), 2)
            seal_raw = seal_rate
            seal_note = f"涨停 {up_count} 家，炸板 {zb_count} 家。涨停 ÷（涨停 + 炸板）× 100。"
        else:
            seal_rate = None
            seal_raw = 50.0
            seal_note = "当日无触板记录，计中性 50 分。"
    else:
        seal_raw = None
        seal_note = "未采集炸板池，未计分。"

    # 4. Yesterday limit-up today's average performance
    yesterday_zt_change = None
    if yesterday_zt:
        changes = []
        for code, info in yesterday_zt.items():
            if code in stocks:
                changes.append(stocks[code]["change"])
            elif isinstance(info, dict) and info.get("change") is not None:
                changes.append(info["change"])
        if changes:
            yesterday_zt_change = round(fmean(changes), 4)
            yzt_raw = 50.0 + 10.0 * yesterday_zt_change
            yzt_note = (
                f"昨日涨停池有效匹配 {len(changes)} 家，今日平均涨跌 {yesterday_zt_change:+.2f}%。"
                "50 加上涨跌值的 10 倍，限制在 0–100。"
            )
        else:
            yzt_raw = None
            yzt_note = "昨日涨停池未匹配到今日有效行情，未计分。"
    elif snapshot.get("yesterday_zt_change") is not None:
        yesterday_zt_change = round(float(snapshot["yesterday_zt_change"]), 4)
        yzt_raw = 50.0 + 10.0 * yesterday_zt_change
        yzt_note = f"昨日涨停股今日平均涨跌 {yesterday_zt_change:+.2f}%。50 加上涨跌值的 10 倍，限制在 0–100。"
    else:
        yzt_raw = None
        yzt_note = "未采集昨日涨停池，未计分。"

    # 5. Max consecutive limit-up height
    max_lbc = None
    if up is not None:
        max_lbc = max(up.values(), default=0)
    elif snapshot.get("max_lbc") is not None:
        max_lbc = int(snapshot["max_lbc"])
    if max_lbc is not None:
        height_raw = 0.0 if max_lbc <= 1 else 20.0 * (max_lbc - 1)
        height_note = f"当日最高连板 {max_lbc} 板。20 ×（连板数 − 1），封顶 100。"
    else:
        height_raw = None
        height_note = "缺少涨停池连板数据，未计分。"

    # 6. Market turnover vs past 20 snapshots
    prev_amounts = [d["amount"] for d in past_market[-20:] if d.get("amount") and d["amount"] > 0]
    amount_ratio = None
    if total_amount is not None and total_amount > 0 and prev_amounts:
        avg_amt = fmean(prev_amounts)
        amount_ratio = round(total_amount / avg_amt, 4)
        amt_raw = 50.0 * amount_ratio
        amt_note = (
            f"成交额 {total_amount:,.0f} 元，前 {len(prev_amounts)} 次均额 {avg_amt:,.0f} 元，"
            f"放量 {amount_ratio:.3f} 倍。倍数 × 50。"
        )
    else:
        amt_raw = None
        amt_note = (
            f"成交额 {total_amount:,.0f} 元。缺少此前快照，无法比较。"
            if total_amount is not None
            else "缺少当日成交额。"
        )

    money_score, parts, weight = weighted_score(
        SENTIMENT_NAMES,
        SENTIMENT_WEIGHTS,
        (adv_raw, ud_raw, seal_raw, yzt_raw, height_raw, amt_raw),
        (adv_note, ud_note, seal_note, yzt_note, height_note, amt_note),
        min_weight=60,
    )

    return dict(
        score=money_score,
        weight=weight,
        parts=parts,
        summary=_sentiment_summary(money_score),
        adv=adv,
        dec=dec,
        up_count=up_count,
        down_count=down_count,
        zb_count=zb_count,
        max_lbc=max_lbc,
        seal_rate=seal_rate,
        yesterday_zt_change=yesterday_zt_change,
        amount=total_amount,
        amount_ratio=amount_ratio,
        enthusiasm=dict(
            score=None,
            status="phase2",
            label="热情度（二期接入）",
            note="公开讨论/关注榜将在二期接入；当前阶段仅展示赚钱效应与人气榜命中。",
        ),
    )


def assign_member_roles(members, board_avg_change=None):
    """Tag board members with rule-based roles: 龙头 / 中军 / 跟风 / 掉队.

    Mutates copies of member dicts and returns a new list with `role` and `roles`.
    """
    if not members:
        return []
    enriched = [{**m, "roles": []} for m in members]

    # 龙头: highest lbc >= 1; tie-break by earliest fbt, then highest amount, then code.
    limit_ups = [m for m in enriched if (m.get("lbc") or 0) >= 1]
    leader_key = None
    if limit_ups:
        leader = min(
            limit_ups,
            key=lambda m: (
                -(m.get("lbc") or 0),
                m.get("fbt") or "99:99:99",
                -(m.get("amount") or 0),
                m["key"],
            ),
        )
        leader_key = leader["key"]
        reason = f"板块内连板最高（{leader['lbc']} 板）"
        if leader.get("fbt"):
            reason += f"，首次封板 {leader['fbt']}"
        leader["roles"].append(dict(code="leader", label=ROLE_LABELS["leader"], reason=reason))

    # 中军: largest turnover among rising stocks.
    core_candidates = [
        m for m in enriched if (m.get("amount") or 0) > 0 and (m.get("change") or 0) > 0
    ]
    core_key = None
    if core_candidates:
        core = min(core_candidates, key=lambda m: (-(m.get("amount") or 0), m["key"]))
        core_key = core["key"]
        core["roles"].append(
            dict(
                code="core",
                label=ROLE_LABELS["core"],
                reason=f"板块内成交额最大（{core['amount']:,.0f} 元）且当日上涨",
            )
        )

    # 跟风 / 掉队
    for m in enriched:
        if m["key"] not in (leader_key, core_key):
            if (m.get("lbc") or 0) >= 1 or (m.get("change") is not None and m["change"] >= 5.0):
                why = (
                    "当日涨停"
                    if (m.get("lbc") or 0) >= 1
                    else f"当日涨幅 {m['change']:+.2f}%（≥5%）"
                )
                m["roles"].append(
                    dict(
                        code="follower",
                        label=ROLE_LABELS["follower"],
                        reason=f"{why}，非龙头或中军",
                    )
                )
        if (
            board_avg_change is not None
            and board_avg_change > 1.0
            and m.get("change") is not None
            and m["change"] < 0
        ):
            m["roles"].append(
                dict(
                    code="laggard",
                    label=ROLE_LABELS["laggard"],
                    reason=f"板块均涨 {board_avg_change:+.2f}%（>1%），个股下跌 {m['change']:+.2f}%",
                )
            )
        m["role"] = m["roles"][0]["label"] if m["roles"] else None
        m["role_code"] = m["roles"][0]["code"] if m["roles"] else None

    return enriched
