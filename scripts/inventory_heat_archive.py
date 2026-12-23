"""Read-only inventory & restore-drill report for market heat archive directories.

Never modifies DuckDB or source snapshots. Run against any AI_QUANT_CACHE_DIR:
    python scripts/inventory_heat_archive.py --cache-dir /var/lib/ai-quant/data/cache
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from ai_quant_assistant.storage.heat_archive import HeatArchiveStore


def main() -> None:
    parser = argparse.ArgumentParser(description="只读盘点市场热度归档目录")
    parser.add_argument("--cache-dir", required=True, help="AI_QUANT_CACHE_DIR 路径")
    parser.add_argument("--manifest", action="store_true", help="输出含 SHA-256 的文件清单")
    parser.add_argument("--drill", action="store_true", help="在隔离临时目录执行恢复校验")
    args = parser.parse_args()

    store = HeatArchiveStore(Path(args.cache_dir))
    report = {
        "inventory": store.inventory(),
    }
    if args.manifest:
        report["manifest"] = store.archive_manifest()
    if args.drill:
        report["restore_drill"] = store.restore_drill()
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
