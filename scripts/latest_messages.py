#!/usr/bin/env python3
"""Print the most recent iMessage/SMS/RCS messages you received, from the Mac Messages database.

Usage: python3 latest_messages.py [count] [--json]
Read-only, standard library only, makes no network calls.
"""
import argparse
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

DB = Path.home() / "Library/Messages/chat.db"
APPLE_EPOCH = 978307200  # 2001-01-01 UTC, in Unix seconds

QUERY = """
SELECT m.date, m.service, h.id, m.text, m.attributedBody, m.cache_has_attachments
FROM message m
LEFT JOIN handle h ON h.ROWID = m.handle_id
WHERE m.is_from_me = 0
  AND m.item_type = 0                             -- skip group renames, joins, etc.
  AND COALESCE(m.associated_message_type, 0) = 0  -- skip tapback reactions
ORDER BY m.date DESC
LIMIT ?
"""


def decode_body(blob):
    """Newer macOS versions often leave `text` empty and store it in this blob."""
    if not blob or b"NSString" not in blob:
        return None
    data = blob.split(b"NSString", 1)[1][5:]
    if not data:
        return None
    if data[0] == 0x81:
        start, length = 3, int.from_bytes(data[1:3], "little")
    elif data[0] == 0x82:
        start, length = 5, int.from_bytes(data[1:5], "little")
    else:
        start, length = 1, data[0]
    return data[start:start + length].decode("utf-8", errors="replace")


def latest(count, db=DB):
    con = sqlite3.connect(f"{Path(db).as_uri()}?mode=ro", uri=True)
    try:
        rows = con.execute(QUERY, (count,)).fetchall()
    finally:
        con.close()
    result = []
    for date, service, sender, text, body, has_attachment in rows:
        seconds = date / 1e9 if date > 1e11 else date
        content = (text or decode_body(body) or "").replace("\ufffc", "").strip()
        if not content:
            content = "[attachment]" if has_attachment else "[no text]"
        result.append({
            "received": datetime.fromtimestamp(seconds + APPLE_EPOCH).strftime("%Y-%m-%d %H:%M:%S"),
            "from": sender or "unknown",
            "service": service,
            "text": content,
        })
    return result


def main():
    parser = argparse.ArgumentParser(description="Show your latest received messages.")
    parser.add_argument("count", nargs="?", type=int, default=3)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if args.count < 1:
        parser.error("count must be at least 1")
    try:
        messages = latest(args.count)
    except sqlite3.Error as err:
        sys.exit(f"Could not read {DB}: {err}\n"
                 "Give your terminal app Full Disk Access in System Settings > "
                 "Privacy & Security, then quit and reopen it.")
    if args.json:
        print(json.dumps(messages, indent=2, ensure_ascii=False))
    else:
        for m in messages:
            print(f"{m['received']}  {m['from']}  ({m['service']})\n  {m['text']}\n")


if __name__ == "__main__":
    main()
