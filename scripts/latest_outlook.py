#!/usr/bin/env python3
"""Print the most recent emails in your Outlook inbox, using Microsoft Graph.

First run:  python3 latest_outlook.py --client-id YOUR_APP_ID
After that: python3 latest_outlook.py [count] [--json] [--full]
Sign out:   python3 latest_outlook.py --logout

Read-only (Mail.Read), standard library only. Talks only to Microsoft.
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

LOGIN = "https://login.microsoftonline.com"
GRAPH = "https://graph.microsoft.com/v1.0"
SCOPE = "offline_access https://graph.microsoft.com/Mail.Read"
STATE = Path.home() / ".config/latest_outlook/state.json"


def request(url, form=None, token=None, extra_headers=None):
    """Return (HTTP status, parsed JSON)."""
    data = urllib.parse.urlencode(form).encode() if form else None
    headers = {"Accept": "application/json", **(extra_headers or {})}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as err:
        try:
            return err.code, json.load(err)
        except ValueError:
            return err.code, {}
    except urllib.error.URLError as err:
        sys.exit(f"Could not reach Microsoft: {err.reason}")


def load_state():
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {}


def save_state(state):
    STATE.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = STATE.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    # Created readable by your user account only: it holds the sign-in token.
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(state, f)
    os.replace(tmp, STATE)


def explain(body):
    return body.get("error_description") or body.get("error") or "unknown error"


def sign_in(base, client_id):
    """Device code sign-in: you enter a short code on Microsoft's own page."""
    status, dev = request(f"{base}/devicecode", {"client_id": client_id, "scope": SCOPE})
    if status != 200:
        sys.exit(f"Sign-in could not start: {explain(dev)}")
    print(f"Open {dev['verification_uri']} and enter the code {dev['user_code']}",
          file=sys.stderr)
    wait = int(dev.get("interval", 5))
    deadline = time.time() + int(dev["expires_in"])
    while time.time() < deadline:
        time.sleep(wait)
        status, body = request(f"{base}/token", {
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            "client_id": client_id,
            "device_code": dev["device_code"],
        })
        if status == 200:
            return body
        if body.get("error") == "slow_down":
            wait += 5
        elif body.get("error") != "authorization_pending":
            sys.exit(f"Sign-in failed: {explain(body)}")
    sys.exit("The code expired. Run the script again.")


def access_token(state):
    base = f"{LOGIN}/{state['tenant']}/oauth2/v2.0"
    tokens = None
    if state.get("refresh_token"):
        status, body = request(f"{base}/token", {
            "grant_type": "refresh_token",
            "client_id": state["client_id"],
            "refresh_token": state["refresh_token"],
            "scope": SCOPE,
        })
        if status == 200:
            tokens = body
        elif body.get("error") not in ("invalid_grant", "interaction_required"):
            sys.exit(f"Could not refresh the sign-in: {explain(body)}")
    if tokens is None:
        tokens = sign_in(base, state["client_id"])
    state["refresh_token"] = tokens.get("refresh_token", state.get("refresh_token"))
    save_state(state)
    return tokens["access_token"]


def latest(count, token, full=False):
    query = urllib.parse.urlencode({
        "$top": count,
        "$orderby": "receivedDateTime desc",
        "$select": "receivedDateTime,from,subject,bodyPreview,isRead" + (",body" if full else ""),
    })
    # Ask for plain text instead of HTML, so codes and links are easy to read.
    headers = {"Prefer": 'outlook.body-content-type="text"'} if full else None
    status, body = request(f"{GRAPH}/me/mailFolders/inbox/messages?{query}", token=token,
                           extra_headers=headers)
    if status != 200:
        error = body.get("error") or {}
        sys.exit(f"Could not read mail (HTTP {status}): {error.get('message', 'unknown error')}")
    result = []
    for m in body["value"]:
        sender = (m.get("from") or {}).get("emailAddress") or {}
        received = datetime.fromisoformat(m["receivedDateTime"].replace("Z", "+00:00"))
        result.append({
            "received": received.astimezone().strftime("%Y-%m-%d %H:%M:%S"),
            "from_name": sender.get("name") or "",
            "from_address": sender.get("address") or "unknown",
            "subject": m.get("subject") or "(no subject)",
            "preview": " ".join((m.get("bodyPreview") or "").split()),
            "read": m.get("isRead"),
        })
        if full:
            result[-1]["body"] = (m.get("body") or {}).get("content") or ""
    return result


def main():
    parser = argparse.ArgumentParser(description="Show your latest Outlook inbox emails.")
    parser.add_argument("count", nargs="?", type=int, default=3)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--full", action="store_true", help="with --json: include the whole email")
    parser.add_argument("--client-id", help="Application (client) ID; saved after sign-in")
    parser.add_argument("--tenant", help="default: common. Use your tenant ID for a single-tenant app")
    parser.add_argument("--logout", action="store_true", help="delete the saved sign-in")
    args = parser.parse_args()
    if args.logout:
        STATE.unlink(missing_ok=True)
        print("Saved sign-in deleted.")
        return
    if not 1 <= args.count <= 1000:
        parser.error("count must be between 1 and 1000")

    state = load_state()
    client_id = args.client_id or state.get("client_id")
    tenant = args.tenant or state.get("tenant") or "common"
    if not client_id:
        parser.error("first run needs --client-id YOUR_APP_ID")
    if (client_id, tenant) != (state.get("client_id"), state.get("tenant")):
        state = {"client_id": client_id, "tenant": tenant}

    emails = latest(args.count, access_token(state), args.full)
    if args.json:
        print(json.dumps(emails, indent=2, ensure_ascii=False))
        return
    for e in emails:
        unread = "" if e["read"] else "  [unread]"
        print(f"{e['received']}  {e['from_name']} <{e['from_address']}>{unread}")
        print(f"  {e['subject']}\n  {e['preview']}\n")


if __name__ == "__main__":
    main()
