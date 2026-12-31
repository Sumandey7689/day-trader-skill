#!/usr/bin/env python3
"""Option chain loader, OI/PCR analyzer, and Black-Scholes-Merton Greeks calculator.

Strict anti-fabrication guarantee:
- NEVER generates synthetic/fake market premiums, OI, PCR, or IV.
- Only parses real option chain files (NSE JSON, normalized JSON, CSV) or
  sanctioned broker API feeds configured via environment variables.
- Computes BSM Greeks (Delta, Gamma, Theta, Vega) ONLY when real market IV,
  spot, strike, and expiry are present in the feed.
"""

import base64
import csv
import datetime
import hashlib
import hmac
import json
import math
import os
import struct
import time
import urllib.parse
import urllib.request

from nse_core import to_ist, utc_now


def _norm_cdf(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_pdf(x):
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def bsm_greeks(spot, strike, t_years, iv_pct, option_type, r=0.065):
    """Compute Black-Scholes-Merton Greeks from real market IV (%).

    Returns dict with delta, gamma, theta (per calendar day), vega (per 1% IV),
    or None if inputs are invalid.
    """
    if spot <= 0 or strike <= 0 or iv_pct is None or iv_pct <= 0 or t_years <= 0:
        return None
    sigma = float(iv_pct) / 100.0
    sqrt_t = math.sqrt(t_years)
    d1 = (math.log(spot / strike) + (r + 0.5 * sigma * sigma) * t_years) / (sigma * sqrt_t)
    d2 = d1 - sigma * sqrt_t
    pdf_d1 = _norm_pdf(d1)

    if option_type.upper() == "CE":
        delta = _norm_cdf(d1)
        theta_annual = -(spot * pdf_d1 * sigma) / (2.0 * sqrt_t) - r * strike * math.exp(-r * t_years) * _norm_cdf(d2)
    else:
        delta = _norm_cdf(d1) - 1.0
        theta_annual = -(spot * pdf_d1 * sigma) / (2.0 * sqrt_t) + r * strike * math.exp(-r * t_years) * _norm_cdf(-d2)

    gamma = pdf_d1 / (spot * sigma * sqrt_t)
    vega_per_1pct = (spot * pdf_d1 * sqrt_t) / 100.0
    theta_per_day = theta_annual / 365.0

    return {
        "delta": round(delta, 4),
        "gamma": round(gamma, 6),
        "theta": round(theta_per_day, 2),
        "vega": round(vega_per_1pct, 2),
        "greeks_source": "BSM_FROM_FEED_IV",
    }


def _parse_expiry_date(exp_str):
    if not exp_str:
        return None
    s = str(exp_str).strip()
    for fmt in ("%Y-%m-%d", "%d-%b-%Y", "%d-%m-%Y", "%Y/%m/%d"):
        try:
            return datetime.datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _time_to_expiry_years(expiry_date, now_ist):
    if not expiry_date:
        return None
    exp_dt = datetime.datetime.combine(expiry_date, datetime.time(15, 30))
    sec = (exp_dt - now_ist).total_seconds()
    # Minimum 15 minutes remaining to avoid division by zero on expiry close
    sec = max(sec, 900.0)
    return sec / (365.0 * 24.0 * 3600.0)


def _normalize_nse_records(data):
    """Normalize official NSE option-chain JSON format (`records.data`)."""
    records = data.get("records") or {}
    rows = records.get("data") or []
    spot = records.get("underlyingValue")
    timestamp = records.get("timestamp")
    out_rows = []
    for row in rows:
        strike = row.get("strikePrice")
        exp = row.get("expiryDate")
        for opt_type, key in (("CE", "CE"), ("PE", "PE")):
            leg = row.get(key)
            if not leg:
                continue
            out_rows.append({
                "strike": float(strike),
                "type": opt_type,
                "expiry": leg.get("expiryDate") or exp,
                "ltp": leg.get("lastPrice"),
                "bid": leg.get("bidprice"),
                "ask": leg.get("askPrice"),
                "oi": leg.get("openInterest"),
                "change_oi": leg.get("changeinOpenInterest"),
                "volume": leg.get("totalTradedVolume"),
                "iv": leg.get("impliedVolatility"),
                "delta": leg.get("delta"),
                "gamma": leg.get("gamma"),
                "theta": leg.get("theta"),
                "vega": leg.get("vega"),
            })
    return {
        "source": data.get("source") or "NSE Option Chain JSON",
        "timestamp_ist": timestamp or data.get("timestamp_ist"),
        "live_status": data.get("live_status") or "SNAPSHOT / EXPORTED",
        "spot": float(spot) if spot is not None else None,
        "rows": out_rows,
    }


def _load_option_chain_file(path):
    if not os.path.isfile(path):
        raise FileNotFoundError(f"Option chain file not found: {path}")
    if path.lower().endswith(".csv"):
        rows = []
        with open(path, encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            for r in reader:
                def _f(k):
                    v = r.get(k)
                    return float(v) if v not in (None, "", "NA", "null") else None
                rows.append({
                    "strike": _f("strike"),
                    "type": (r.get("type") or "").strip().upper(),
                    "expiry": (r.get("expiry") or "").strip(),
                    "ltp": _f("ltp"),
                    "bid": _f("bid"),
                    "ask": _f("ask"),
                    "oi": _f("oi"),
                    "change_oi": _f("change_oi"),
                    "volume": _f("volume"),
                    "iv": _f("iv"),
                    "delta": _f("delta"),
                    "gamma": _f("gamma"),
                    "theta": _f("theta"),
                    "vega": _f("vega"),
                })
        return {
            "source": f"Option chain CSV ({path})",
            "timestamp_ist": None,
            "live_status": "SNAPSHOT / CSV",
            "spot": None,
            "rows": rows,
        }

    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if "records" in data and isinstance(data["records"], dict):
        return _normalize_nse_records(data)
    return {
        "source": data.get("source") or f"Option chain JSON ({path})",
        "timestamp_ist": data.get("timestamp_ist"),
        "live_status": data.get("live_status") or "SNAPSHOT / JSON",
        "spot": data.get("spot"),
        "rows": data.get("rows") or data.get("contracts") or [],
    }


def _compute_totp(secret, ts=None):
    """Return 6-digit RFC 6238 TOTP string from a base32 secret without third-party libs."""
    clean = str(secret or "").strip().replace(" ", "").upper()
    pad = "=" * ((8 - len(clean) % 8) % 8)
    key = base64.b32decode(clean + pad)
    counter = int((time.time() if ts is None else ts) // 30)
    h = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = h[-1] & 0x0F
    code = (struct.unpack(">I", h[offset:offset + 4])[0] & 0x7FFFFFFF) % 1000000
    return f"{code:06d}"


def _jwt_expiry_epoch(token):
    """Decode `exp` claim from JWT payload without verifying signature."""
    try:
        parts = str(token or "").split(".")
        if len(parts) < 2:
            return None
        b64 = parts[1] + "=" * ((4 - len(parts[1]) % 4) % 4)
        payload = json.loads(base64.urlsafe_b64decode(b64.encode("utf-8")).decode("utf-8"))
        return float(payload.get("exp")) if payload.get("exp") is not None else None
    except Exception:
        return None


def _renew_dhan_token(client_id, token):
    """Extend an active DhanHQ v2 token by another 24 hours via /v2/RenewToken."""
    req = urllib.request.Request(
        "https://api.dhan.co/v2/RenewToken",
        headers={"Accept": "application/json", "dhanClientId": client_id, "access-token": token},
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return (data.get("accessToken") or data.get("token") or (data.get("data") or {}).get("accessToken") or "").strip()


def _generate_dhan_token_totp(client_id, pin, totp_secret):
    """Generate a fresh 24-hour DhanHQ access token using client_id, PIN, and TOTP."""
    qs = urllib.parse.urlencode({
        "dhanClientId": client_id,
        "pin": str(pin).strip(),
        "totp": _compute_totp(totp_secret),
    })
    req = urllib.request.Request(
        f"https://auth.dhan.co/app/generateAccessToken?{qs}",
        data=b"",
        headers={"Accept": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return (data.get("accessToken") or data.get("token") or (data.get("data") or {}).get("accessToken") or "").strip()


def _dhan_creds_path():
    root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for cand in (os.path.join("trader", "dhan.json"), os.path.join(root_dir, "trader", "dhan.json")):
        if os.path.isfile(cand):
            return cand
    return None


def _save_dhan_token(path, data, new_token):
    data["access_token"] = new_token
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)


_LAST_FORCE_REFRESH_TS = 0.0


def _ensure_fresh_dhan_token(client_id, token, pin="", totp_secret="", creds_path=None, creds_data=None, force_refresh=False):
    """Auto-renew expiring tokens (< 2h left) and auto-regenerate expired/revoked tokens when PIN+TOTP exist."""
    global _LAST_FORCE_REFRESH_TS
    exp = _jwt_expiry_epoch(token) if token else None
    now = time.time()
    new_tok = ""
    if (not force_refresh) and token and exp and 0 < (exp - now) <= 7200:
        try:
            new_tok = _renew_dhan_token(client_id, token)
        except Exception:
            new_tok = ""
    needs_regen = (not new_tok) and (
        force_refresh or (not token) or (exp is not None and exp <= now + 60)
    )
    if needs_regen and client_id and pin and totp_secret:
        if (not force_refresh) or (now - _LAST_FORCE_REFRESH_TS >= 60):
            if force_refresh:
                _LAST_FORCE_REFRESH_TS = now
            try:
                new_tok = _generate_dhan_token_totp(client_id, pin, totp_secret)
            except Exception:
                new_tok = ""
    if new_tok and creds_path and isinstance(creds_data, dict):
        try:
            _save_dhan_token(creds_path, creds_data, new_tok)
        except Exception:
            pass
    return new_tok or token


def _get_dhan_credentials(force_refresh=False):
    """Read DhanHQ client_id & access_token from environment or optional local trader/dhan.json."""
    client_id = os.environ.get("DHAN_CLIENT_ID", "").strip()
    token = os.environ.get("DHAN_ACCESS_TOKEN", "").strip()
    pin = os.environ.get("DHAN_PIN", "").strip()
    totp_secret = os.environ.get("DHAN_TOTP_SECRET", "").strip()
    if client_id and (token or (pin and totp_secret)):
        tok = _ensure_fresh_dhan_token(
            client_id, token, pin=pin, totp_secret=totp_secret, force_refresh=force_refresh
        )
        return client_id, tok
    cand = _dhan_creds_path()
    if cand:
        try:
            with open(cand, encoding="utf-8") as fh:
                d = json.load(fh)
            cid = str(d.get("client_id") or d.get("DHAN_CLIENT_ID") or "").strip()
            tok = str(d.get("access_token") or d.get("DHAN_ACCESS_TOKEN") or "").strip()
            p = str(d.get("pin") or d.get("DHAN_PIN") or "").strip()
            sec = str(d.get("totp_secret") or d.get("DHAN_TOTP_SECRET") or "").strip()
            if cid and (tok or (p and sec)):
                fresh_tok = _ensure_fresh_dhan_token(
                    cid, tok, pin=p, totp_secret=sec, creds_path=cand, creds_data=d, force_refresh=force_refresh
                )
                return cid, fresh_tok
        except Exception:
            pass
    return "", ""


def _dhan_post(url, payload_dict, client_id, token):
    payload = json.dumps(payload_dict).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "client-id": client_id,
            "access-token": token,
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _is_dhan_auth_error(err):
    if not isinstance(err, urllib.error.HTTPError):
        return False
    body = ""
    try:
        body = err.read().decode("utf-8", errors="replace").lower()
    except Exception:
        body = ""
    # Error 806 means Data API subscription is inactive, not an expired/revoked access token.
    if ("806" in body) or ("not subscribed" in body):
        return False
    if err.code in (401, 403):
        return True
    return ("808" in body) or ("invalid token" in body) or ("authentication failed" in body)


def _try_dhan_option_chain(expiry_str=None, underlying_scrip=13, underlying_seg="IDX_I"):
    """Optional sanctioned DhanHQ v2 option chain call if user set env or trader/dhan.json credentials."""
    client_id, token = _get_dhan_credentials()
    if not (client_id and token):
        return None
    refreshed = False

    def _post_with_retry(url, payload):
        nonlocal client_id, token, refreshed
        try:
            return _dhan_post(url, payload, client_id, token)
        except Exception as exc:
            if (not refreshed) and _is_dhan_auth_error(exc):
                refreshed = True
                new_cid, new_tok = _get_dhan_credentials(force_refresh=True)
                if new_cid and new_tok:
                    client_id, token = new_cid, new_tok
                    return _dhan_post(url, payload, client_id, token)
            raise

    try:
        chosen_exp = expiry_str
        # Fetch live index expiry list from Dhan so holiday-shifted expiries always match exchange records
        try:
            exp_resp = _post_with_retry(
                "https://api.dhan.co/v2/optionchain/expirylist",
                {"UnderlyingScrip": int(underlying_scrip), "UnderlyingSeg": str(underlying_seg)},
            )
            exp_list = exp_resp.get("data") or []
            if isinstance(exp_list, list) and exp_list:
                if not chosen_exp or chosen_exp not in exp_list:
                    chosen_exp = str(exp_list[0])
        except Exception:
            pass
        if not chosen_exp:
            return None

        raw = _post_with_retry(
            "https://api.dhan.co/v2/optionchain",
            {
                "UnderlyingScrip": int(underlying_scrip),
                "UnderlyingSeg": str(underlying_seg),
                "Expiry": chosen_exp,
            },
        )
        oc = ((raw.get("data") or {}).get("oc")) or {}
        last_price = (raw.get("data") or {}).get("last_price")
        rows = []
        for strike_str, legs in oc.items():
            strike = float(strike_str)
            for opt_type, leg_key in (("CE", "ce"), ("PE", "pe")):
                leg = legs.get(leg_key)
                if not leg:
                    continue
                greeks = leg.get("greeks") or {}
                oi = leg.get("oi")
                prev_oi = leg.get("previous_oi")
                oi_chg = leg.get("oi_change")
                if oi_chg is None and oi is not None and prev_oi is not None:
                    oi_chg = oi - prev_oi
                rows.append({
                    "strike": strike,
                    "type": opt_type,
                    "expiry": chosen_exp,
                    "ltp": leg.get("last_price"),
                    "bid": leg.get("top_bid_price"),
                    "ask": leg.get("top_ask_price"),
                    "oi": oi,
                    "change_oi": oi_chg,
                    "volume": leg.get("volume"),
                    "iv": leg.get("implied_volatility"),
                    "delta": greeks.get("delta"),
                    "gamma": greeks.get("gamma"),
                    "theta": greeks.get("theta"),
                    "vega": greeks.get("vega"),
                })
        return {
            "source": "DhanHQ v2 Option Chain API",
            "timestamp_ist": to_ist(utc_now()).strftime("%Y-%m-%d %H:%M:%S+05:30"),
            "live_status": "LIVE (DhanHQ API)",
            "spot": float(last_price) if last_price is not None else None,
            "rows": rows,
        }
    except Exception as e:
        return {"error": f"DhanHQ option chain request failed: {e}"}


def analyze_option_chain(
    spot_price,
    target_expiry=None,
    option_chain_path=None,
    now_ist=None,
    risk_free_rate=0.065,
    underlying_scrip=13,
    underlying_seg="IDX_I",
):
    """Load and analyze reliable option chain data; never fabricates if unavailable."""
    if now_ist is None:
        now_ist = to_ist(utc_now())

    loaded = None
    notes = []

    if option_chain_path:
        loaded = _load_option_chain_file(option_chain_path)
    else:
        cid, tok = _get_dhan_credentials()
        if cid and tok:
            exp_iso = target_expiry.isoformat() if isinstance(target_expiry, datetime.date) else target_expiry
            dhan = _try_dhan_option_chain(
                exp_iso,
                underlying_scrip=underlying_scrip,
                underlying_seg=underlying_seg,
            )
            if dhan and "error" in dhan:
                notes.append(dhan["error"])
            elif dhan:
                loaded = dhan

    if not loaded or not loaded.get("rows"):
        extra = (" (" + "; ".join(notes) + ")") if notes else ""
        return {
            "available": False,
            "reason": (
                "No reliable option chain feed loaded" + extra + ". NSE India public endpoint blocks automated requests (403/404) "
                "and Yahoo Finance does not provide ^NSEI options. Supply --option-chain <file.json|csv> or set "
                "DHAN_CLIENT_ID/DHAN_ACCESS_TOKEN. No option premiums, OI, PCR, IV, or Greeks were fabricated."
            ),
            "notes": notes,
            "contracts": {},
        }

    spot = loaded.get("spot") or spot_price
    rows = loaded["rows"]
    # Filter to target_expiry if multiple expiries exist in file
    exp_str_target = target_expiry.isoformat() if isinstance(target_expiry, datetime.date) else target_expiry
    exp_dates = sorted({r.get("expiry") for r in rows if r.get("expiry")})
    chosen_expiry = exp_str_target if exp_str_target in exp_dates else (exp_dates[0] if exp_dates else exp_str_target)
    if chosen_expiry:
        filtered = [r for r in rows if not r.get("expiry") or _parse_expiry_date(r.get("expiry")) == _parse_expiry_date(chosen_expiry) or r.get("expiry") == chosen_expiry]
        if filtered:
            rows = filtered

    total_ce_oi = sum(float(r["oi"]) for r in rows if r.get("type") == "CE" and r.get("oi") is not None)
    total_pe_oi = sum(float(r["oi"]) for r in rows if r.get("type") == "PE" and r.get("oi") is not None)
    total_ce_vol = sum(float(r["volume"]) for r in rows if r.get("type") == "CE" and r.get("volume") is not None)
    total_pe_vol = sum(float(r["volume"]) for r in rows if r.get("type") == "PE" and r.get("volume") is not None)

    pcr_oi = round(total_pe_oi / total_ce_oi, 3) if total_ce_oi > 0 else None
    pcr_vol = round(total_pe_vol / total_ce_vol, 3) if total_ce_vol > 0 else None

    ce_rows = [r for r in rows if r.get("type") == "CE" and r.get("oi") is not None]
    pe_rows = [r for r in rows if r.get("type") == "PE" and r.get("oi") is not None]
    max_ce_oi_row = max(ce_rows, key=lambda r: r["oi"]) if ce_rows else None
    max_pe_oi_row = max(pe_rows, key=lambda r: r["oi"]) if pe_rows else None

    # Max Pain calculation
    strikes = sorted({float(r["strike"]) for r in rows if r.get("strike") is not None})
    max_pain_strike = None
    if strikes and (ce_rows or pe_rows):
        best_payout = None
        for test_s in strikes:
            payout = 0.0
            for r in ce_rows:
                if test_s > r["strike"]:
                    payout += (test_s - r["strike"]) * float(r["oi"])
            for r in pe_rows:
                if test_s < r["strike"]:
                    payout += (r["strike"] - test_s) * float(r["oi"])
            if best_payout is None or payout < best_payout:
                best_payout = payout
                max_pain_strike = int(test_s) if test_s == int(test_s) else test_s

    # Enrich contracts and compute BSM Greeks ONLY where feed IV is present & Greeks missing
    exp_date_obj = _parse_expiry_date(chosen_expiry)
    t_years = _time_to_expiry_years(exp_date_obj, now_ist) if exp_date_obj else None
    contracts = {}
    for r in rows:
        strike = r.get("strike")
        opt_type = (r.get("type") or "").upper()
        if strike is None or opt_type not in ("CE", "PE"):
            continue
        item = dict(r)
        has_feed_greeks = all(item.get(g) is not None for g in ("delta", "gamma", "theta", "vega"))
        if has_feed_greeks:
            item["greeks_source"] = "FEED"
        elif spot and t_years and item.get("iv") and float(item["iv"]) > 0:
            bsm = bsm_greeks(float(spot), float(strike), t_years, float(item["iv"]), opt_type, r=risk_free_rate)
            if bsm:
                item.update(bsm)
        else:
            item["greeks_source"] = "UNAVAILABLE"
        key = f"{int(strike) if strike == int(strike) else strike}_{opt_type}"
        contracts[key] = item

    # ATM IV
    atm_iv = None
    if spot and strikes:
        nearest_s = min(strikes, key=lambda s: abs(s - spot))
        ns_key = int(nearest_s) if nearest_s == int(nearest_s) else nearest_s
        ivs = []
        for ot in ("CE", "PE"):
            c = contracts.get(f"{ns_key}_{ot}")
            if c and c.get("iv") is not None:
                ivs.append(float(c["iv"]))
        if ivs:
            atm_iv = round(sum(ivs) / len(ivs), 2)

    pcr_bias = "NEUTRAL"
    if pcr_oi is not None:
        if pcr_oi >= 1.15:
            pcr_bias = "BULLISH"
        elif pcr_oi <= 0.80:
            pcr_bias = "BEARISH"

    return {
        "available": True,
        "source": loaded["source"],
        "live_status": loaded["live_status"],
        "timestamp_ist": loaded.get("timestamp_ist") or "Unknown timestamp in file",
        "spot": spot,
        "expiry": str(chosen_expiry),
        "total_ce_oi": int(total_ce_oi),
        "total_pe_oi": int(total_pe_oi),
        "pcr_oi": pcr_oi,
        "pcr_volume": pcr_vol,
        "pcr_bias": pcr_bias,
        "resistance_oi_strike": int(max_ce_oi_row["strike"]) if max_ce_oi_row else None,
        "resistance_oi": int(max_ce_oi_row["oi"]) if max_ce_oi_row else None,
        "support_oi_strike": int(max_pe_oi_row["strike"]) if max_pe_oi_row else None,
        "support_oi": int(max_pe_oi_row["oi"]) if max_pe_oi_row else None,
        "max_pain": max_pain_strike,
        "atm_iv": atm_iv,
        "underlying_scrip": int(underlying_scrip),
        "underlying_seg": str(underlying_seg),
        "contracts": contracts,
    }
