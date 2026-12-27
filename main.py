"""Sandbox entrypoint for predicted-predictions-week-01 (program/v1, Python 3.13, stdlib only).

Copies PREDICTED.json from the repository root (/bot) to /output/PREDICTED.json.
Live trading runs on your own infrastructure using starter/python/main.py or starter/node/bot.mjs;
this sandbox runs with no network and env_secrets: false.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import sys


def main() -> int:
    bot_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    output_dir.mkdir(parents=True, exist_ok=True)
    src = bot_dir / "PREDICTED.json"
    dst = output_dir / "PREDICTED.json"
    try:
        shutil.copyfile(src, dst)
    except OSError as exc:
        print(f"PREDICTED.json could not be copied from {bot_dir}: {exc}", file=sys.stderr)
        return 1
    # Verify the copied file: parse it back as JSON and print a one-line
    # startup summary, so a truncated or corrupt copy fails loudly here
    # instead of surfacing later as a mysterious missing-entry error.
    import json

    try:
        with dst.open(encoding="utf-8") as fh:
            receipt = json.load(fh)
    except (OSError, ValueError) as exc:
        print(f"PREDICTED.json copy at {dst} is not valid JSON: {exc}", file=sys.stderr)
        return 1
    handle = receipt.get("handle", "?") if isinstance(receipt, dict) else "?"
    bind_order_id = "?"
    inner_receipt = receipt.get("receipt") if isinstance(receipt, dict) else None
    if isinstance(inner_receipt, dict):
        bind_order_id = str(inner_receipt.get("order_id", "?"))
    print(f"startup: agent={handle} bind_order={bind_order_id} dst={dst}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
