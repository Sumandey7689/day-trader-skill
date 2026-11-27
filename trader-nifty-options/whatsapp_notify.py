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
import urllib.error
import urllib.request

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

DEFAULT_URL = "https://wprecharge.online/api/messages/send"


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


def load_whatsapp_config():
    url = os.environ.get("WP_API_URL", "").strip()
    key = os.environ.get("WP_API_KEY", "").strip()
    rec_env = os.environ.get("WP_RECIPIENTS") or os.environ.get("WP_RECIPIENT") or ""
    recipients = _normalize_recipients(rec_env)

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
                break
            except Exception:
                pass

    return {
        "api_url": url or DEFAULT_URL,
        "api_key": key,
        "recipients": recipients,
        "recipient": ", ".join(recipients),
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


def send_whatsapp(content, recipient=None, api_key=None, api_url=None, timeout=15):
    """Send a TEXT WhatsApp message to one or multiple configured recipients."""
    cfg = load_whatsapp_config()
    url = api_url or cfg["api_url"]
    key = api_key or cfg["api_key"]
    targets = _normalize_recipients(recipient) if recipient else cfg["recipients"]

    if not key:
        return {"ok": False, "error": "Missing WhatsApp API key (set WP_API_KEY or trader/whatsapp.json)."}
    if not targets:
        return {"ok": False, "error": "Missing WhatsApp recipient (set WP_RECIPIENT or trader/whatsapp.json)."}

    results = [_send_single(url, key, num, content, timeout=timeout) for num in targets]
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
