#!/usr/bin/env python3
"""WhatsApp notification helper for NIFTY 50 NSE trading alerts.

Reads configuration from environment variables (`WP_API_URL`, `WP_API_KEY`,
`WP_RECIPIENT` / `WP_RECIPIENTS`) or local gitignored `trader/whatsapp.json`.
Supports single or multiple WhatsApp recipients.
"""

import argparse
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

DEFAULT_URL = "https://wprecharge.online/api/messages/send"
DEFAULT_SEND_DELAY_SEC = 3.0
_SEND_LOCK = threading.Lock()
_LAST_SEND_MONOTONIC = None


def _normalize_recipients(val):
    if not val:
        return []
    raw_items = val if isinstance(val, (list, tuple)) else str(val).split(",")
    out = []
    seen = set()
    for item in raw_items:
        digits = re.sub(r"\D+", "", str(item or ""))
        if not digits:
            continue
        if len(digits) == 10:
            digits = "91" + digits
        if digits not in seen:
            seen.add(digits)
            out.append(digits)
    return out


def _parse_delay_sec(val, default=DEFAULT_SEND_DELAY_SEC):
    if val is None or str(val).strip() == "":
        return default
    try:
        parsed = float(val)
        return max(0.0, parsed)
    except Exception:
        return default


def load_whatsapp_config():
    url = os.environ.get("WP_API_URL", "").strip()
    key = os.environ.get("WP_API_KEY", "").strip()
    rec_env = os.environ.get("WP_RECIPIENTS") or os.environ.get("WP_RECIPIENT") or ""
    recipients = _normalize_recipients(rec_env)
    delay_env = os.environ.get("WP_SEND_DELAY_SEC", "").strip()
    send_delay_sec = _parse_delay_sec(delay_env, default=None)

    root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for cand in (os.path.join("trader", "whatsapp.json"), os.path.join(root_dir, "trader", "whatsapp.json")):
        if os.path.isfile(cand):
            try:
                with open(cand, encoding="utf-8") as fh:
                    d = json.load(fh)
                url = url or str(d.get("api_url") or "").strip()
                key = key or str(d.get("api_key") or "").strip()
                if not recipients:
                    recipients = _normalize_recipients(d.get("recipients") or d.get("recipient"))
                if send_delay_sec is None and "send_delay_sec" in d:
                    send_delay_sec = _parse_delay_sec(d.get("send_delay_sec"), default=DEFAULT_SEND_DELAY_SEC)
                break
            except Exception:
                pass

    if send_delay_sec is None:
        send_delay_sec = DEFAULT_SEND_DELAY_SEC

    return {
        "api_url": url or DEFAULT_URL,
        "api_key": key,
        "recipients": recipients,
        "recipient": ", ".join(recipients),
        "send_delay_sec": send_delay_sec,
    }


def _send_single(url, key, to_num, content, timeout=15):
    payload = json.dumps({
        "recipient": str(to_num).strip(),
        "messageType": "TEXT",
        "content": str(content),
    }).encode("utf-8")

    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "x-api-key": key,
            "User-Agent": "nifty-trader-skill/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(body)
            except Exception:
                parsed = body
            ok = (200 <= resp.status < 300) and (not isinstance(parsed, dict) or parsed.get("success") is not False)
            return {"ok": ok, "status": resp.status, "recipient": to_num, "response": parsed}
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")
        return {"ok": False, "status": e.code, "recipient": to_num, "error": f"HTTP {e.code}: {err_body}"}
    except Exception as e:
        return {"ok": False, "recipient": to_num, "error": str(e)}


def send_whatsapp(content, recipient=None, api_key=None, api_url=None, timeout=15, delay_sec=None):
    """Send a TEXT WhatsApp message to one or multiple configured recipients.

    Enforces a pacing delay (default 3.0s) between consecutive sends to avoid
    WhatsApp 'waiting for this message' and rate-burst issues.
    """
    global _LAST_SEND_MONOTONIC
    cfg = load_whatsapp_config()
    url = api_url or cfg["api_url"]
    key = api_key or cfg["api_key"]
    targets = _normalize_recipients(recipient) if recipient else cfg["recipients"]
    delay = cfg["send_delay_sec"] if delay_sec is None else _parse_delay_sec(delay_sec, default=DEFAULT_SEND_DELAY_SEC)

    if not key:
        return {"ok": False, "error": "Missing WhatsApp API key (set WP_API_KEY or trader/whatsapp.json)."}
    if not targets:
        return {"ok": False, "error": "Missing WhatsApp recipient (set WP_RECIPIENT or trader/whatsapp.json)."}

    results = []
    with _SEND_LOCK:
        for num in targets:
            if _LAST_SEND_MONOTONIC is not None and delay > 0:
                elapsed = time.monotonic() - _LAST_SEND_MONOTONIC
                remaining = delay - elapsed
                if remaining > 0:
                    time.sleep(remaining)
            res = _send_single(url, key, num, content, timeout=timeout)
            _LAST_SEND_MONOTONIC = time.monotonic()
            results.append(res)
    all_ok = all(r.get("ok") for r in results)
    errs = [f"{r.get('recipient')}: {r.get('error') or r.get('response')}" for r in results if not r.get("ok")]
    out = {
        "ok": all_ok,
        "status": results[0].get("status") if len(results) == 1 else [r.get("status") for r in results],
        "recipient": ", ".join(targets),
        "recipients": targets,
        "results": results,
    }
    if errs:
        out["error"] = "; ".join(errs)
    elif len(results) == 1:
        out["response"] = results[0].get("response")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="Send WhatsApp trading notification")
    ap.add_argument("-m", "--message", help="Message text to send")
    ap.add_argument("-f", "--file", help="Read message text from file")
    ap.add_argument("--recipient", help="Override WhatsApp recipient(s), comma-separated")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    if args.file:
        with open(args.file, encoding="utf-8") as fh:
            msg = fh.read().strip()
    elif args.message:
        msg = args.message
    else:
        msg = sys.stdin.read().strip()

    if not msg:
        print("Error: empty message", file=sys.stderr)
        return 1

    res = send_whatsapp(msg, recipient=args.recipient)
    if args.json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
    else:
        if res.get("ok"):
            print(f"WhatsApp SENT to {res['recipient']}")
        else:
            print(f"WhatsApp FAILED: {res.get('error')}", file=sys.stderr)
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
