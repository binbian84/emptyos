#!/usr/bin/env python3
"""Smoke test: print recent Gmail message metadata (read-only). Run OUTSIDE the daemon.

Proves the read-only connection works before any classifier logic is wired in.
Prints ONLY metadata (sender / subject / date / Gmail snippet) — never message
bodies. No kernel import.

Usage:
  python scripts/gmail_recent.py                 # 10 most recent
  python scripts/gmail_recent.py 20 "newer_than:30d"
  python scripts/gmail_recent.py --newsletter-updates [--cursor checkpoint.json]
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
NEWSLETTER_SENDERS = (
    "rahul@programmerweekly.com", "rahul@founderweekly.com", "rahul@pythonweekly.com",
)
NEWSLETTER_QUERY = (
    "in:inbox newer_than:30d {" + " ".join(f"from:{sender}" for sender in NEWSLETTER_SENDERS) + "}"
)


def _load_client():
    spec = importlib.util.spec_from_file_location(
        "gmail_client", REPO / "plugins" / "gmail" / "client.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _newsletter_args(args: list[str]):
    parser = argparse.ArgumentParser(description="Read newsletter metadata using a Gmail history cursor.")
    parser.add_argument("--cursor", type=Path, help="Path to previously consumed output or cursor JSON")
    options = parser.parse_args(args)
    if not options.cursor:
        return None
    try:
        value = json.loads(options.cursor.read_text(encoding="utf-8"))
        value = value.get("cursor", value) if isinstance(value, dict) else value
    except (OSError, ValueError) as error:
        parser.error(str(error))
    if not isinstance(value, dict):
        parser.error("Cursor JSON must contain an object")
    return value


def main() -> int:
    newsletter = sys.argv[1:2] == ["--newsletter-updates"]
    previous = _newsletter_args(sys.argv[2:]) if newsletter else None
    client = _load_client()
    secrets = REPO / "data" / "secrets"
    creds = client.load_credentials(secrets)
    if creds is None:
        print("No Gmail token. Run: python scripts/gmail_auth.py")
        return 2
    if newsletter:
        result = client.search_updates(
            creds, NEWSLETTER_QUERY, previous, exact_senders=NEWSLETTER_SENDERS, required_label="INBOX",
        )
        print(json.dumps(result))
        return 0
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 10
    query = sys.argv[2] if len(sys.argv) > 2 else ""
    prof = client.get_profile(creds)
    print(f"Account: {prof.get('emailAddress','?')}  |  query={query!r}  |  showing {n}\n")
    for m in client.recent_meta(creds, query, n):
        print(f"• {m['date'][:25]:25}  {m['from'][:35]:35}  {m['subject'][:50]}")
        if m["snippet"]:
            print(f"    {m['snippet'][:90]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
