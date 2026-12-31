#!/usr/bin/env python3
"""Market data loader for NSE NIFTY 50 (Yahoo Finance + offline bundles).

Tracks exact source, IST timestamp, and live-vs-delayed status for every bar
and quote. Drops unclosed live ticks/in-progress candles so signals never repaint.
"""

import datetime
import gzip
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

from nse_core import (
    NSE_CLOSE,
    NSE_OPEN,
    ist_iso,
    session,
    to_ist,
    ts_of,
    utc_now,
    utc_of,
)

UA = "Mozilla/5.0 (compatible; nifty-day-trader/2.0)"
HOSTS = ("query2", "query1")
PAUSE = 0.25
BACKOFF = 3.0
SLEEP = time.sleep


class MarketDataError(Exception):
    pass


def fetch_yahoo_chart(symbol, rng="60d", interval="5m", timeout=15):
    """Fetch Yahoo Finance v8 chart JSON with query2->query1 fallback."""
    enc = urllib.parse.quote(symbol, safe="")
    path = f"/v8/finance/chart/{enc}?range={rng}&interval={interval}&includePrePost=false"
    last_err = None
    for host in HOSTS:
        url = f"https://{host}.finance.yahoo.com{path}"
        for attempt in range(2):
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                last_err = f"HTTP {e.code} from {host} for {symbol}"
                if e.code == 429 and attempt == 0:
                    SLEEP(BACKOFF)
                    continue
                if e.code in (429, 500, 502, 503, 504):
                    break
                raise MarketDataError(last_err)
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                last_err = f"network error from {host} for {symbol}: {e}"
                break
    raise MarketDataError(last_err or f"failed to fetch {symbol}")


def load_json_file(path):
    if path.endswith(".gz"):
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            return json.load(fh)
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def parse_yahoo_bars(payload, interval_sec, now_utc=None, allow_unclosed=False):
    """Convert Yahoo v8 chart JSON into clean IST-tagged OHLCV bars.

    Filters out null OHLC bars, off-grid live ticks, bars outside NSE regular
    session (for intraday intervals), and unclosed bars unless allow_unclosed.
    """
    chart = (payload or {}).get("chart", {})
    err = chart.get("error")
    if err:
        raise MarketDataError(str(err))
    results = chart.get("result") or []
    if not results:
        return [], {}
    res = results[0]
    meta = res.get("meta") or {}
    timestamps = res.get("timestamp") or []
    quote = ((res.get("indicators") or {}).get("quote") or [{}])[0]
    opens = quote.get("open") or []
    highs = quote.get("high") or []
    lows = quote.get("low") or []
    closes = quote.get("close") or []
    vols = quote.get("volume") or []

    if now_utc is None:
        now_utc = utc_now()

    is_intraday = interval_sec < 86400
    bars = []
    seen_ts = set()
    for i, ts in enumerate(timestamps):
        if ts is None or i >= len(opens) or i >= len(highs) or i >= len(lows) or i >= len(closes):
            continue
        o, h, l, c = opens[i], highs[i], lows[i], closes[i]
        if o is None or h is None or l is None or c is None:
            continue
        ts_int = int(ts)
        if ts_int in seen_ts:
            continue
        seen_ts.add(ts_int)

        bar_utc = utc_of(ts_int)
        bar_ist = to_ist(bar_utc)
        if is_intraday:
            # Drop off-grid live tick (not aligned to interval minutes from 09:15)
            bar_min = bar_ist.hour * 60 + bar_ist.minute
            open_min = NSE_OPEN.hour * 60 + NSE_OPEN.minute
            step_min = interval_sec // 60
            if (bar_min - open_min) % step_min != 0 or bar_ist.second != 0:
                continue
            sess = session(bar_ist.date())
            if not sess:
                continue
            if not (sess[0] <= bar_ist.time() < sess[1]):
                continue
            # Ensure bar is completed
            close_utc = bar_utc + datetime.timedelta(seconds=interval_sec)
            if not allow_unclosed and close_utc > now_utc:
                continue

        v = float(vols[i]) if i < len(vols) and vols[i] is not None else 0.0
        bars.append({
            "ts": ts_int,
            "ist_dt": bar_ist,
            "ist_date": bar_ist.date().isoformat(),
            "ist_str": bar_ist.strftime("%Y-%m-%d %H:%M"),
            "open": float(o),
            "high": float(h),
            "low": float(l),
            "close": float(c),
            "volume": v,
        })
    bars.sort(key=lambda b: b["ts"])
    return bars, meta


def load_nifty_bundle(
    now_utc=None,
    offline_path=None,
    range_5m="60d",
    range_15m="60d",
    range_1h="60d",
    range_1d="6mo",
    symbol="^NSEI",
    volume_proxy_symbol="NIFTYBEES.NS",
):
    """Load index bars (5m, 15m, 1h, 1d), optional volume proxy ETF, and ^INDIAVIX."""
    if now_utc is None:
        now_utc = utc_now()
    sym = str(symbol or "^NSEI").strip()
    vol_sym = str(volume_proxy_symbol).strip() if volume_proxy_symbol else ""

    raw = {}
    if offline_path:
        if os.path.isdir(offline_path):
            mapping = {
                "nsei_5m": "NSEI-5m.json",
                "nsei_15m": "NSEI-15m.json",
                "nsei_1h": "NSEI-1h.json",
                "nsei_1d": "NSEI-1d.json",
                "bees_5m": "NIFTYBEES-5m.json",
                "bees_15m": "NIFTYBEES-15m.json",
                "vix_1d": "INDIAVIX-1d.json",
            }
            for k, fname in mapping.items():
                p = os.path.join(offline_path, fname)
                if not os.path.isfile(p) and os.path.isfile(p + ".gz"):
                    p = p + ".gz"
                if os.path.isfile(p):
                    raw[k] = load_json_file(p)
        else:
            bundle = load_json_file(offline_path)
            if "chart" in bundle:
                raw["nsei_5m"] = bundle
            else:
                raw = bundle
        source_label = f"Offline market bundle ({offline_path})"
        live_status = "OFFLINE / HISTORICAL SNAPSHOT"
    else:
        raw["nsei_5m"] = fetch_yahoo_chart(sym, rng=range_5m, interval="5m")
        SLEEP(PAUSE)
        raw["nsei_15m"] = fetch_yahoo_chart(sym, rng=range_15m, interval="15m")
        SLEEP(PAUSE)
        raw["nsei_1h"] = fetch_yahoo_chart(sym, rng=range_1h, interval="1h")
        SLEEP(PAUSE)
        raw["nsei_1d"] = fetch_yahoo_chart(sym, rng=range_1d, interval="1d")
        SLEEP(PAUSE)
        if vol_sym:
            try:
                raw["bees_5m"] = fetch_yahoo_chart(vol_sym, rng="5d", interval="5m")
                SLEEP(PAUSE)
                raw["bees_15m"] = fetch_yahoo_chart(vol_sym, rng="5d", interval="15m")
            except MarketDataError:
                pass
        try:
            raw["vix_1d"] = fetch_yahoo_chart("^INDIAVIX", rng="5d", interval="1d")
        except MarketDataError:
            pass
        proxy_note = f", {vol_sym} volume proxy" if vol_sym else ""
        source_label = f"Yahoo Finance ({sym} spot{proxy_note}, ^INDIAVIX)"
        live_status = "DELAYED / UNOFFICIAL (Yahoo Finance public endpoint; verify on NSE/BSE/broker terminal)"

    bars_5m, meta_5m = parse_yahoo_bars(raw.get("nsei_5m"), 300, now_utc=now_utc) if raw.get("nsei_5m") else ([], {})
    bars_15m, _ = parse_yahoo_bars(raw.get("nsei_15m"), 900, now_utc=now_utc) if raw.get("nsei_15m") else ([], {})
    bars_1h, _ = parse_yahoo_bars(raw.get("nsei_1h"), 3600, now_utc=now_utc) if raw.get("nsei_1h") else ([], {})
    bars_1d, _ = parse_yahoo_bars(raw.get("nsei_1d"), 86400, now_utc=now_utc) if raw.get("nsei_1d") else ([], {})
    bees_5m, _ = parse_yahoo_bars(raw.get("bees_5m"), 300, now_utc=now_utc) if raw.get("bees_5m") else ([], {})
    bees_15m, _ = parse_yahoo_bars(raw.get("bees_15m"), 900, now_utc=now_utc) if raw.get("bees_15m") else ([], {})

    india_vix = None
    vix_time_ist = None
    if raw.get("vix_1d"):
        v_bars, v_meta = parse_yahoo_bars(raw["vix_1d"], 86400, now_utc=now_utc)
        if v_meta.get("regularMarketPrice") is not None:
            india_vix = round(float(v_meta["regularMarketPrice"]), 2)
        elif v_bars:
            india_vix = round(v_bars[-1]["close"], 2)
        if v_meta.get("regularMarketTime"):
            vix_time_ist = ist_iso(utc_of(v_meta["regularMarketTime"]))

    reg_time = meta_5m.get("regularMarketTime")
    quote_ist = ist_iso(utc_of(reg_time)) if reg_time else (bars_5m[-1]["ist_str"] + ":00+05:30" if bars_5m else None)
    spot_price = meta_5m.get("regularMarketPrice")
    if spot_price is None and bars_5m:
        spot_price = bars_5m[-1]["close"]

    return {
        "source": source_label,
        "live_status": live_status,
        "quote_timestamp_ist": quote_ist,
        "spot_price": round(float(spot_price), 2) if spot_price is not None else None,
        "india_vix": india_vix,
        "vix_timestamp_ist": vix_time_ist,
        "bars_5m": bars_5m,
        "bars_15m": bars_15m,
        "bars_1h": bars_1h,
        "bars_1d": bars_1d,
        "bees_5m": bees_5m,
        "bees_15m": bees_15m,
        "meta_5m": meta_5m,
    }
