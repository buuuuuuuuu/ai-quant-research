"""Opening decisions use only information observable at the auction."""

from math import isfinite

import pandas as pd


def opening_block(symbol: str, side: str, price, previous) -> str:
    if any(pd.isna(v) or not isfinite(v) or v <= 0 for v in (price, previous)):
        return "missing_raw_open_or_previous_close"
    # Retain the existing board approximation and tolerance for rounded prices.
    limit = 0.10
    if symbol.startswith(("4", "8", "92")):
        limit = 0.30
    elif symbol.startswith(("300", "301", "688")):
        limit = 0.20
    ratio = float(price) / float(previous) - 1
    if side == "buy" and ratio >= limit - 0.002:
        return "opening_at_upper_price_limit"
    if side == "sell" and ratio <= -limit + 0.002:
        return "opening_at_lower_price_limit"
    return ""
