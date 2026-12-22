"""Six-stage sentiment cycle state machine (explanatory research model cycle-v1).

Strictly forward-causal: output for any day depends ONLY on S on or before that day.
Threshold checks use unrounded floats. No missing-value bridging or retroactive rewriting.
If trading-calendar continuity cannot be verified, stage classification pauses honestly.
"""

from __future__ import annotations

CYCLE_VERSION = "cycle-v1"
STAGES = ("冰点", "修复", "发酵", "高潮", "分歧", "退潮")
INSTANT_STAGES = frozenset({"冰点", "高潮"})

RULES = [
    {"order": 1, "stage": "冰点", "condition": "H ≤ 20", "confirm": "当日确认"},
    {"order": 2, "stage": "退潮", "condition": "D ≤ −10", "confirm": "连续 2 日确认"},
    {"order": 3, "stage": "高潮", "condition": "H ≥ 80 且 D ≥ 0", "confirm": "当日确认"},
    {"order": 4, "stage": "修复", "condition": "H < 50 且 D ≥ 5", "confirm": "连续 2 日确认"},
    {"order": 5, "stage": "发酵", "condition": "H ≥ 50 且 D ≥ 5", "confirm": "连续 2 日确认"},
    {"order": 6, "stage": "分歧", "condition": "H ≥ 50 且 D ≤ −5", "confirm": "连续 2 日确认"},
    {
        "order": 7,
        "stage": "延续",
        "condition": "其他情况保持已确认阶段；无则观察中",
        "confirm": "—",
    },
]


def _pick_candidate(h: float, d: float) -> tuple[str | None, str]:
    """Top-down first-match rule evaluation on unrounded (H, D)."""
    if h <= 20.0:
        return "冰点", f"H={h:.2f} ≤ 20，命中规则 1（冰点，当日确认）"
    if d <= -10.0:
        return "退潮", f"D={d:+.2f} ≤ −10，命中规则 2（退潮）"
    if h >= 80.0 and d >= 0.0:
        return "高潮", f"H={h:.2f} ≥ 80 且 D={d:+.2f} ≥ 0，命中规则 3（高潮，当日确认）"
    if h < 50.0 and d >= 5.0:
        return "修复", f"H={h:.2f} < 50 且 D={d:+.2f} ≥ 5，命中规则 4（修复）"
    if h >= 50.0 and d >= 5.0:
        return "发酵", f"H={h:.2f} ≥ 50 且 D={d:+.2f} ≥ 5，命中规则 5（发酵）"
    if h >= 50.0 and d <= -5.0:
        return "分歧", f"H={h:.2f} ≥ 50 且 D={d:+.2f} ≤ −5，命中规则 6（分歧）"
    return None, f"H={h:.2f}，D={d:+.2f}，未触发新阶段，按规则 7 延续"


def compute_cycle(
    observations: list[dict],
    *,
    cutoff: str | None = None,
    calendar_verified: bool = True,
) -> dict:
    """Run causal six-stage cycle classification over ordered trading-day observations.

    When `calendar_verified` is False (trading calendar missing or incomplete), stage
    classification is halted so missing trading days are never compressed into fake adjacency.
    """
    filtered = [o for o in observations if (cutoff is None or o["date"] <= cutoff)]
    rows = []
    confirmed: str | None = None
    prev_confirmed: str | None = None
    streak = 0
    candidate: str | None = None
    candidate_days = 0
    s_buf: list[float | None] = []

    for o in filtered:
        day = o["date"]
        s_val = o.get("score")
        s_num = float(s_val) if (s_val is not None) else None

        if not calendar_verified:
            pause_reason = (
                "交易日历缺失或不完整，无法证明相邻交易日连续性，暂停阶段判断（不压缩缺失日）"
            )
            rows.append(
                dict(
                    date=day,
                    score=round(s_num, 2) if s_num is not None else None,
                    temp_h=None,
                    momentum_d=None,
                    rule_version=CYCLE_VERSION,
                    stage="观察中",
                    display_label="日历缺失 · 暂停判定",
                    candidate_stage=None,
                    candidate_progress=None,
                    confirmed=False,
                    prev_stage=None,
                    streak_days=0,
                    reason=pause_reason,
                    missing_reason=pause_reason,
                    inputs=[],
                )
            )
            continue

        if o.get("calendar_gap") is True:
            # Explicit unmapped calendar gap resets the warm-up buffer completely.
            s_buf.clear()
            confirmed = prev_confirmed = candidate = None
            streak = candidate_days = 0

        s_buf.append(s_num)

        # Require 6 consecutive valid trading-day scores (T-5 .. T).
        window = s_buf[-6:]
        if len(window) < 6 or any(v is None for v in window):
            missing_reason = (
                f"连续有效交易日不足 6 日（当前窗口 {sum(v is not None for v in window)}/6）"
                if len(window) < 6
                else "最近 6 个连续交易日内存在缺分，按规则清空候选并重新预热"
            )
            confirmed = None
            prev_confirmed = None
            streak = 0
            candidate = None
            candidate_days = 0
            rows.append(
                dict(
                    date=day,
                    score=round(s_num, 2) if s_num is not None else None,
                    temp_h=None,
                    momentum_d=None,
                    rule_version=CYCLE_VERSION,
                    stage="观察中",
                    display_label="观察中",
                    candidate_stage=None,
                    candidate_progress=None,
                    confirmed=False,
                    prev_stage=None,
                    streak_days=0,
                    reason=missing_reason,
                    missing_reason=missing_reason,
                    inputs=window,
                )
            )
            continue

        h_now = (window[3] + window[4] + window[5]) / 3.0
        h_prev = (window[0] + window[1] + window[2]) / 3.0
        d_now = h_now - h_prev
        hit, hit_reason = _pick_candidate(h_now, d_now)

        if hit is None:
            candidate = None
            candidate_days = 0
            if confirmed is not None:
                streak += 1
                display = confirmed
                is_conf = True
                reason = hit_reason + f"（维持 {confirmed}，连续 {streak} 日）"
            else:
                streak = 0
                display = "观察中"
                is_conf = False
                reason = hit_reason + "（尚无已确认阶段，保持观察中）"
        elif hit in INSTANT_STAGES:
            candidate = None
            candidate_days = 0
            if confirmed == hit:
                streak += 1
            else:
                prev_confirmed = confirmed
                confirmed = hit
                streak = 1
            display = confirmed
            is_conf = True
            reason = hit_reason
        elif hit == confirmed:
            candidate = None
            candidate_days = 0
            streak += 1
            display = confirmed
            is_conf = True
            reason = hit_reason + f"（维持已确认阶段 {confirmed}）"
        else:
            if candidate == hit:
                candidate_days += 1
            else:
                candidate = hit
                candidate_days = 1
            if candidate_days >= 2:
                prev_confirmed = confirmed
                confirmed = hit
                streak = 1
                candidate = None
                candidate_days = 0
                display = confirmed
                is_conf = True
                reason = hit_reason + f"（连续 2 日命中，正式确认 {confirmed}）"
            else:
                display = "候选 · 1/2"
                is_conf = False
                if confirmed is not None:
                    streak += 1
                reason = hit_reason + f"（{hit} 候选 · 1/2，不回改历史）"

        rows.append(
            dict(
                date=day,
                score=round(s_num, 2),
                temp_h=round(h_now, 2),
                momentum_d=round(d_now, 2),
                rule_version=CYCLE_VERSION,
                stage=confirmed or "观察中",
                display_label=f"{hit}（候选 · 1/2）"
                if (not is_conf and candidate == hit and hit is not None)
                else display,
                candidate_stage=candidate,
                candidate_progress=(f"{candidate_days}/2" if candidate else None),
                confirmed=is_conf,
                prev_stage=prev_confirmed,
                streak_days=streak if confirmed is not None else 0,
                reason=reason,
                missing_reason=None,
                inputs=[round(v, 2) for v in window],
            )
        )

    # Transition counts: strictly adjacent valid CONFIRMED trading-day pairs (never cross gaps!).
    matrix: dict[str, dict[str, int]] = {s: {t: 0 for t in STAGES} for s in STAGES}
    totals: dict[str, int] = {s: 0 for s in STAGES}
    total_pairs = 0
    first_date = last_date = None
    if calendar_verified:
        for idx in range(1, len(rows)):
            a, b = rows[idx - 1], rows[idx]
            if a["confirmed"] and b["confirmed"] and a["stage"] in matrix and b["stage"] in matrix:
                matrix[a["stage"]][b["stage"]] += 1
                totals[a["stage"]] += 1
                total_pairs += 1
                if first_date is None:
                    first_date = a["date"]
                last_date = b["date"]

    transitions = []
    for src in STAGES:
        den = totals[src]
        cells = []
        for dst in STAGES:
            num = matrix[src][dst]
            cells.append(
                dict(
                    target=dst,
                    count=num,
                    rate=(round(100.0 * num / den, 1) if den >= 20 else None),
                )
            )
        transitions.append(
            dict(
                source=src,
                total_pairs=den,
                sufficient=(den >= 20),
                cells=cells,
            )
        )

    return dict(
        rule_version=CYCLE_VERSION,
        calendar_verified=calendar_verified,
        rules=RULES,
        stages=list(STAGES),
        rows=rows,
        current=rows[-1] if rows else None,
        transitions=dict(
            start_date=first_date,
            end_date=last_date,
            total_pairs=total_pairs,
            rule_version=CYCLE_VERSION,
            note=(
                "仅统计相邻有效且已确认交易日对的观察频率，来源样本 < 20 对仅显示次数，不代表预测概率。"
                if calendar_verified
                else "交易日历缺失或不完整，已暂停统计相邻交易日转移频数。"
            ),
            rows=transitions,
        ),
    )
