"""Versioned title-level topic counts. A topic describes language, never its author."""

import re
import unicodedata
from statistics import fmean

VERSION = "forum-v1"
BASELINE = 5
MIN_TITLES = 30
MIN_BARS = 3
# Each match is binary per title and topic, including repeated synonyms.
TOPICS = {
    "family": (
        "宝妈",
        "家庭理财",
        "家庭理财 家庭存款 家庭积蓄 家庭资产 家用钱 奶粉钱 奶粉基金 孩子学费 教育金 养老金 养老钱 房贷钱 生活费 压岁钱",
    ),
    "novice": (
        "小白",
        "新手入场",
        "新手 小白 萌新 刚开户 第一次买股 第一次炒股 刚入市 刚入股市 怎么开户 怎么买股票 如何开户 求带 入门求教",
    ),
    "veteran": (
        "老鸟",
        "经验型讨论",
        "估值中枢 自由现金流 资产负债率 净资产收益率 市盈率 市净率 风险敞口 仓位管理 仓位控制 止损纪律 盈亏比 量价背离 缩量回调 放量突破 回测 复盘",
    ),
    "frenzy": (
        "狂热",
        "追涨与加杠杆",
        "满仓 梭哈 加杠杆 借钱炒股 借钱买股 追涨 追高 无脑买 闭眼买 冲天炮 allin",
    ),
    "panic": (
        "恐慌",
        "割肉与退出",
        "割肉 清仓 恐慌 跑路 逃命 崩盘 亏麻了 亏惨了 销户 再也不炒股 退出股市 一键清空",
    ),
}
PAIRS = {"experience": ("novice", "veteran"), "emotion": ("frenzy", "panic")}
NO_DIVERGENCE = "未达背离条件"


def labels(key):
    left, right = PAIRS[key]
    a, b = TOPICS[left][0], TOPICS[right][0]
    return (f"{a}升 · {b}降", f"{a}降 · {b}升", NO_DIVERGENCE)


def _pattern(words):
    return re.compile(
        "|".join(
            r"(?<![a-z])allin(?![a-z])" if w == "allin" else re.escape(w) for w in words.split()
        )
    )


PATTERNS = {key: _pattern(item[2]) for key, item in TOPICS.items()}
DOUBT = re.compile(
    r"不敢|不该|不要|不能|不想|不再|不会|不必|不可|没有|没敢|拒绝|切勿|千万别|别再|别去|莫要|谨防|能否|是否|该不该|[?吗]"
    rf"|(?:不|没|别|勿|莫|未)(?={PATTERNS['frenzy'].pattern}|{PATTERNS['panic'].pattern})"
)


def empty_counts():
    return dict(version=VERSION, titles=0, bars=0, hits=dict.fromkeys(TOPICS, 0))


def count_title(counts, title):
    text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", title).lower())
    if not text:
        return
    counts["titles"] += 1
    counts["bars"] = 1
    matches = {key for key, pattern in PATTERNS.items() if pattern.search(text)}
    # Questions are valid topics (e.g. how to open an account), not action claims.
    if DOUBT.search(text) or {"frenzy", "panic"} <= matches:
        matches.difference_update(("frenzy", "panic"))
    for key in matches:
        counts["hits"][key] += 1


def valid_counts(data, posts, bars):
    if not isinstance(data, dict) or data.get("version") != VERSION:
        return False
    n, b, hits = data.get("titles"), data.get("bars"), data.get("hits")
    return (
        type(n) is int
        and type(b) is int
        and 0 <= n <= posts
        and 0 <= b <= min(n, bars)
        and bool(n) == bool(b)
        and isinstance(hits, dict)
        and hits.keys() == TOPICS.keys()
        and all(type(v) is int and 0 <= v <= n for v in hits.values())
        and hits["frenzy"] + hits["panic"] <= n
    )


def combine(samples):
    """Never infer zero matches for a pre-upgrade or incomplete sample."""
    if not samples:
        return None
    total = empty_counts()
    for row in samples.values():
        counts = row.get("topics")
        if not valid_counts(counts, row["posts"], 1):
            return None
        for key in ("titles", "bars"):
            total[key] += counts[key]
        for key in TOPICS:
            total["hits"][key] += counts["hits"][key]
    return total


def observation(forum, reason):
    if reason:
        return dict(reason=reason)
    data = forum.get("topics")
    if data is None:
        return dict(reason="该快照未记录话题计数，无法补算")
    if not valid_counts(data, forum["posts"], forum["count"]):
        return dict(reason="话题版本或计数异常")
    n, b = data["titles"], data["bars"]
    result = dict(titles=n, bars=b, target=forum["target"], hits=data["hits"], version=VERSION)
    if n < MIN_TITLES or b < MIN_BARS:
        return dict(
            **result, reason=f"至少需要 {MIN_TITLES} 条非空标题，覆盖 {MIN_BARS} 个有帖股吧"
        )
    scores = {k: round(100 * v / n, 2) for k, v in data["hits"].items()}
    coverage = "较多" if n >= 300 and b >= 10 else "中等" if n >= 100 and b >= 5 else "较少"
    return dict(**result, reason=None, coverage=coverage, scores=scores)


def add_divergence(rows):
    """Use only the five preceding snapshots of this channel, including any gaps."""
    for index, row in enumerate(rows):
        if not row.get("scores"):
            continue
        previous = rows[max(0, index - BASELINE) : index]
        row["comparable"] = sum("scores" in item for item in previous)
        if row["comparable"] != BASELINE:
            continue
        means = {key: round(fmean(item["scores"][key] for item in previous), 2) for key in TOPICS}
        changes = {key: round(v - means[key], 2) for key, v in row["scores"].items()}
        row.update(
            baseline=means,
            delta=changes,
            since=previous[0]["day"],
            until=previous[-1]["day"],
            groups={},
        )
        for key, (left, right) in PAIRS.items():
            a, b = changes[left], changes[right]
            group = 0 if a >= 1 and b <= -1 else 1 if a <= -1 and b >= 1 else 2
            row["groups"][key] = labels(key)[group]
