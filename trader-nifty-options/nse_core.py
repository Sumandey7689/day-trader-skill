#!/usr/bin/env python3
"""Shared Indian NSE calendar, IST timezone, and NIFTY 50 helpers.

Standard library only so every skill script can import it without extra deps.
"""

import datetime
import json
import os
import re

IST_OFFSET = datetime.timedelta(hours=5, minutes=30)
EPOCH = datetime.datetime(1970, 1, 1)

NSE_OPEN = datetime.time(9, 15)
NSE_CLOSE = datetime.time(15, 30)
NSE_OPEN_MIN = 9 * 60 + 15
NSE_CLOSE_MIN = 15 * 60 + 30
NSE_SESSION_5M_BARS = 75   # 09:15 to 15:25 starts (75 bars)
NSE_SESSION_15M_BARS = 25  # 09:15 to 15:15 starts (25 bars)

# Official NSE Equity & Equity Derivatives Trading Holidays for 2026
# Source: NSE India Circulars (plus Jan 15 Maharashtra Municipal Election holiday)
NSE_HOLIDAYS = {
    "2026-01-15": "Maharashtra Municipal Corporation Elections",
    "2026-01-26": "Republic Day",
    "2026-03-03": "Holi",
    "2026-03-26": "Shri Ram Navami",
    "2026-03-31": "Shri Mahavir Jayanti",
    "2026-04-03": "Good Friday",
    "2026-04-14": "Dr. Baba Saheb Ambedkar Jayanti",
    "2026-05-01": "Maharashtra Day",
    "2026-05-28": "Bakri Id",
    "2026-06-26": "Muharram",
    "2026-09-14": "Ganesh Chaturthi",
    "2026-10-02": "Mahatma Gandhi Jayanti",
    "2026-10-20": "Dussehra",
    "2026-11-10": "Diwali-Balipratipada",
    "2026-11-24": "Prakash Gurpurb Sri Guru Nanak Dev",
    "2026-12-25": "Christmas",
    # Major known 2027 fixed holidays (verify against NSE circular once published)
    "2027-01-26": "Republic Day",
    "2027-03-26": "Good Friday",
    "2027-08-15": "Independence Day",
    "2027-10-02": "Mahatma Gandhi Jayanti",
    "2027-12-25": "Christmas",
}
NSE_EARLY_CLOSE = {}  # Regular NSE sessions close at 15:30 IST
CALENDAR_YEARS = (2026,)

DEFAULT_CONFIG = {
    "market": "NSE",
    "timezone": "Asia/Kolkata",
    "currency": "INR",
    "symbol": "^NSEI",
    "volume_proxy_symbol": "NIFTYBEES.NS",
    "vix_symbol": "^INDIAVIX",
    "lot_size": 65,
    "strike_step": 50,
    "budget_inr": 100000,
    "cash_buffer_pct": 10,
    "max_position_pct": 50,
    "max_order_inr": 50000,
    "min_order_inr": 500,
    "max_loss_per_trade_inr": 200,
    "max_daily_loss_inr": 1000,
    "target_per_trade_inr": 800,
    "daily_profit_target_inr": 2000,
    "max_trades_per_day": 25,
    "scalp_50pct_mode": True,
    "milestone_step_pts": 3.0,
    "trail_lock_pts": 1.5,
    "trail_gap_pts": 3.0,
    "max_ema5_chase_pts": 18.0,
    "sl_cooldown_min": 5,
    "max_orders_per_day": 50,
    "min_reward_risk": 3.0,
    "require_stop": True,
    "no_entries_before": "09:30",
    "no_entries_after": "15:00",
    "flat_by": "15:15",
    "paper": True,
    "allow_live_execution": False,
    "allow_options": True,
    "allow_margin": False,
    "allow_short": True,
    "broker": "paper",
    "blocked": [],
    "risk_free_rate": 0.065,
    "weekday_instrument_schedule": {
        "Mon": "NIFTY",
        "Tue": "NIFTY",
        "Wed": "SENSEX",
        "Thu": "SENSEX",
        "Fri": "NIFTY",
    },
}

INSTRUMENT_PROFILES = {
    "NIFTY": {
        "key": "NIFTY",
        "label": "NIFTY 50",
        "contract_prefix": "NIFTY",
        "exchange": "NSE",
        "yahoo_symbol": "^NSEI",
        "volume_proxy_symbol": "NIFTYBEES.NS",
        "vix_symbol": "^INDIAVIX",
        "dhan_underlying_scrip": 13,
        "dhan_underlying_seg": "IDX_I",
        "strike_step": 50,
        "lot_size": 65,
        "expiry_weekday": 1,  # Tuesday
        "expiry_label": "Tue",
        "min_spot_sl": 6.0,
        "max_ema5_chase_pts": 18.0,
        "milestone_step_pts": 3.0,
        "trail_lock_pts": 1.5,
        "trail_gap_pts": 3.0,
    },
    "SENSEX": {
        "key": "SENSEX",
        "label": "SENSEX",
        "contract_prefix": "SENSEX",
        "exchange": "BSE",
        "yahoo_symbol": "^BSESN",
        "volume_proxy_symbol": None,
        "vix_symbol": "^INDIAVIX",
        "dhan_underlying_scrip": 51,
        "dhan_underlying_seg": "IDX_I",
        "strike_step": 100,
        "lot_size": 20,
        "expiry_weekday": 3,  # Thursday
        "expiry_label": "Thu",
        "min_spot_sl": 15.0,
        "max_ema5_chase_pts": 60.0,
        "milestone_step_pts": 10.0,
        "trail_lock_pts": 5.0,
        "trail_gap_pts": 10.0,
    },
}

_WEEKDAY_ABBR = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def instrument_for_date(ref_date, cfg=None):
    """Return instrument profile dict for the given date (Mon/Tue/Fri -> NIFTY, Wed/Thu -> SENSEX)."""
    if isinstance(ref_date, datetime.datetime):
        ref_date = ref_date.date()
    sched = (cfg or {}).get("weekday_instrument_schedule") or DEFAULT_CONFIG["weekday_instrument_schedule"]
    day_abbr = _WEEKDAY_ABBR[ref_date.weekday()]
    key = str(sched.get(day_abbr, "NIFTY")).strip().upper()
    if key not in INSTRUMENT_PROFILES:
        key = "NIFTY"
    return dict(INSTRUMENT_PROFILES[key])


def apply_instrument_config(cfg, ref_date=None, instrument_key=None):
    """Return a copy of cfg overlaid with the active instrument's feed, lot size, step, and expiry settings."""
    base = dict(cfg or DEFAULT_CONFIG)
    if instrument_key and str(instrument_key).strip().upper() in INSTRUMENT_PROFILES:
        prof = dict(INSTRUMENT_PROFILES[str(instrument_key).strip().upper()])
    elif ref_date is not None:
        prof = instrument_for_date(ref_date, base)
    else:
        prof = dict(INSTRUMENT_PROFILES["NIFTY"])
    base["instrument"] = prof["key"]
    base["instrument_label"] = prof["label"]
    base["contract_prefix"] = prof["contract_prefix"]
    base["market"] = prof["exchange"]
    base["symbol"] = prof["yahoo_symbol"]
    base["volume_proxy_symbol"] = prof["volume_proxy_symbol"]
    base["dhan_underlying_scrip"] = prof["dhan_underlying_scrip"]
    base["dhan_underlying_seg"] = prof["dhan_underlying_seg"]
    base["strike_step"] = prof["strike_step"]
    base["lot_size"] = prof["lot_size"]
    base["expiry_weekday"] = prof["expiry_weekday"]
    base["expiry_label"] = prof["expiry_label"]
    base["min_spot_sl"] = prof["min_spot_sl"]
    if prof["key"] != "NIFTY":
        base["max_ema5_chase_pts"] = prof["max_ema5_chase_pts"]
        base["milestone_step_pts"] = prof["milestone_step_pts"]
        base["trail_lock_pts"] = prof["trail_lock_pts"]
        base["trail_gap_pts"] = prof["trail_gap_pts"]
    return base

# Core NIFTY 50 & liquid NSE constituents for scanner/news (.NS Yahoo suffix)
NIFTY50_SYMBOLS = [
    ("^NSEI", "NIFTY 50 Index"),
    ("NIFTYBEES.NS", "Nippon India ETF Nifty 50 BeES"),
    ("RELIANCE.NS", "Reliance Industries Ltd"),
    ("HDFCBANK.NS", "HDFC Bank Ltd"),
    ("ICICIBANK.NS", "ICICI Bank Ltd"),
    ("BHARTIARTL.NS", "Bharti Airtel Ltd"),
    ("TCS.NS", "Tata Consultancy Services Ltd"),
    ("INFY.NS", "Infosys Ltd"),
    ("SBIN.NS", "State Bank of India"),
    ("LT.NS", "Larsen & Toubro Ltd"),
    ("ITC.NS", "ITC Ltd"),
    ("AXISBANK.NS", "Axis Bank Ltd"),
    ("KOTAKBANK.NS", "Kotak Mahindra Bank Ltd"),
    ("HINDUNILVR.NS", "Hindustan Unilever Ltd"),
    ("BAJFINANCE.NS", "Bajaj Finance Ltd"),
    ("MARUTI.NS", "Maruti Suzuki India Ltd"),
    ("SUNPHARMA.NS", "Sun Pharmaceutical Industries Ltd"),
    ("M&M.NS", "Mahindra & Mahindra Ltd"),
    ("NTPC.NS", "NTPC Ltd"),
    ("TATAMOTORS.NS", "Tata Motors Ltd"),
    ("TITAN.NS", "Titan Company Ltd"),
    ("ULTRACEMCO.NS", "UltraTech Cement Ltd"),
    ("HCLTECH.NS", "HCL Technologies Ltd"),
    ("ASIANPAINT.NS", "Asian Paints Ltd"),
    ("POWERGRID.NS", "Power Grid Corporation of India Ltd"),
    ("ADANIPORTS.NS", "Adani Ports and Special Economic Zone Ltd"),
    ("ONGC.NS", "Oil and Natural Gas Corporation Ltd"),
    ("COALINDIA.NS", "Coal India Ltd"),
    ("WIPRO.NS", "Wipro Ltd"),
    ("BAJAJFINSV.NS", "Bajaj Finserv Ltd"),
    ("JSWSTEEL.NS", "JSW Steel Ltd"),
    ("TATASTEEL.NS", "Tata Steel Ltd"),
    ("TRENT.NS", "Trent Ltd"),
    ("BEL.NS", "Bharat Electronics Ltd"),
    ("INDUSINDBK.NS", "IndusInd Bank Ltd"),
    ("TECHM.NS", "Tech Mahindra Ltd"),
    ("NESTLEIND.NS", "Nestle India Ltd"),
    ("GRASIM.NS", "Grasim Industries Ltd"),
    ("HINDALCO.NS", "Hindalco Industries Ltd"),
    ("CIPLA.NS", "Cipla Ltd"),
    ("DRREDDY.NS", "Dr. Reddy's Laboratories Ltd"),
    ("EICHERMOT.NS", "Eicher Motors Ltd"),
    ("HEROMOTOCO.NS", "Hero MotoCorp Ltd"),
    ("APOLLOHOSP.NS", "Apollo Hospitals Enterprise Ltd"),
    ("TATACONSUM.NS", "Tata Consumer Products Ltd"),
    ("SBILIFE.NS", "SBI Life Insurance Company Ltd"),
    ("HDFCLIFE.NS", "HDFC Life Insurance Company Ltd"),
    ("BPCL.NS", "Bharat Petroleum Corporation Ltd"),
    ("SHRIRAMFIN.NS", "Shriram Finance Ltd"),
    ("ADANIENT.NS", "Adani Enterprises Ltd"),
    ("BAJAJ-AUTO.NS", "Bajaj Auto Ltd"),
]


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0, tzinfo=None)


def utc_of(ts):
    return EPOCH + datetime.timedelta(seconds=int(ts))


def ts_of(utc):
    return int((utc.replace(tzinfo=None) - EPOCH).total_seconds())


def to_ist(utc):
    """Aware or naive UTC -> naive IST (UTC+05:30)."""
    if utc.tzinfo is not None:
        utc = utc.astimezone(datetime.timezone.utc)
    return utc.replace(tzinfo=None) + IST_OFFSET


def ist_to_utc(local):
    """Naive IST -> naive UTC."""
    return local.replace(tzinfo=None) - IST_OFFSET


def ist_iso(utc):
    return to_ist(utc).replace(microsecond=0).isoformat() + "+05:30"


def parse_now_ist(text):
    """Parse --now string -> naive UTC. Naive inputs are interpreted as IST."""
    if not text:
        return utc_now()
    t = text.strip().replace("Z", "+00:00")
    if re.match(r"^\d{1,2}:\d{2}$", t):
        today_ist = to_ist(utc_now()).date()
        hh, mm = [int(x) for x in t.split(":")]
        return ist_to_utc(datetime.datetime.combine(today_ist, datetime.time(hh, mm)))
    dt = datetime.datetime.fromisoformat(t)
    if dt.tzinfo is None:
        return ist_to_utc(dt)
    return (dt - dt.utcoffset()).replace(tzinfo=None)


def trading_day(d):
    """Return (is_trading_day, reason) for an IST date."""
    if d.weekday() >= 5:
        return False, "weekend"
    name = NSE_HOLIDAYS.get(d.isoformat())
    if name:
        return False, "NSE holiday: " + name
    return True, ""


def session(d):
    """Return (open_time, close_time) in IST or None if NSE is closed."""
    ok, _ = trading_day(d)
    if not ok:
        return None
    return NSE_OPEN, NSE_EARLY_CLOSE.get(d.isoformat(), NSE_CLOSE)


def market_status(now_utc=None):
    if now_utc is None:
        now_utc = utc_now()
    local = to_ist(now_utc)
    d = local.date()
    ok, reason = trading_day(d)
    st = {
        "now_ist": local.strftime("%Y-%m-%d %H:%M"),
        "date": d.isoformat(),
        "weekday": local.strftime("%A"),
        "calendar_known": d.year in CALENDAR_YEARS,
        "open": False,
        "reason": reason,
        "early_close": NSE_EARLY_CLOSE.get(d.isoformat()),
    }
    s = session(d)
    if s:
        o, c = s
        st["opens"] = o.strftime("%H:%M")
        st["closes"] = c.strftime("%H:%M")
        if o <= local.time() < c:
            st["open"] = True
            st["reason"] = "regular NSE session"
        elif local.time() < o:
            st["reason"] = "before NSE open (09:15 IST)"
        else:
            st["reason"] = "after NSE close (15:30 IST)"
    nd = d if (s and local.time() < s[0]) else d + datetime.timedelta(days=1)
    for _ in range(15):
        if session(nd):
            st["next_open"] = "%s 09:15 IST" % nd.isoformat()
            break
        nd += datetime.timedelta(days=1)
    return st


def adjust_expiry_for_holiday(d):
    """If an expiry day falls on a weekend or NSE holiday, shift to prior trading day."""
    cur = d
    for _ in range(10):
        ok, _ = trading_day(cur)
        if ok:
            return cur
        cur -= datetime.timedelta(days=1)
    return d


def next_weekly_expiry(ref_date, weekday=1):
    """Weekly expiry for given weekday (default 1=Tue for NIFTY; 3=Thu for SENSEX), holiday-adjusted."""
    if isinstance(ref_date, datetime.datetime):
        ref_date = ref_date.date()
    target_wd = int(weekday)
    days_ahead = (target_wd - ref_date.weekday()) % 7
    candidate = adjust_expiry_for_holiday(ref_date + datetime.timedelta(days=days_ahead))
    if candidate < ref_date:
        next_exp = ref_date + datetime.timedelta(days=days_ahead + 7)
        candidate = adjust_expiry_for_holiday(next_exp)
    return candidate


def next_monthly_expiry(ref_date, weekday=1):
    """Monthly expiry for given weekday (last Tue=1 for NIFTY; last Thu=3 for SENSEX), holiday-adjusted."""
    if isinstance(ref_date, datetime.datetime):
        ref_date = ref_date.date()
    target_wd = int(weekday)
    for month_offset in (0, 1):
        y = ref_date.year + (ref_date.month - 1 + month_offset) // 12
        m = (ref_date.month - 1 + month_offset) % 12 + 1
        if m == 12:
            last_day = datetime.date(y, 12, 31)
        else:
            last_day = datetime.date(y, m + 1, 1) - datetime.timedelta(days=1)
        back = (last_day.weekday() - target_wd) % 7
        last_wd = last_day - datetime.timedelta(days=back)
        exp = adjust_expiry_for_holiday(last_wd)
        if exp >= ref_date:
            return exp
    return ref_date


def atm_strike(spot, step=50):
    return int(round(float(spot) / step) * step)


def suggest_strikes(spot, direction, step=50):
    """Return {'itm': int, 'atm': int, 'otm': int} strikes for CALL or PUT."""
    atm = atm_strike(spot, step)
    if direction == "CALL":
        return {"itm": atm - step, "atm": atm, "otm": atm + step}
    return {"itm": atm + step, "atm": atm, "otm": atm - step}


def format_inr(value):
    """Format a number in Indian rupee style (₹1,000.00)."""
    sign = "-" if value < 0 else ""
    v = abs(float(value))
    whole = int(v)
    frac = f"{v - whole:.2f}"[1:]
    s = str(whole)
    if len(s) > 3:
        last3 = s[-3:]
        rest = s[:-3]
        groups = []
        while len(rest) > 2:
            groups.append(rest[-2:])
            rest = rest[:-2]
        if rest:
            groups.append(rest)
        s = ",".join(reversed(groups)) + "," + last3
    return f"{sign}₹{s}{frac}"


def load_config(path="trader/config.json"):
    cfg = dict(DEFAULT_CONFIG)
    if path and os.path.isfile(path):
        with open(path, encoding="utf-8") as fh:
            user_cfg = json.load(fh)
        if isinstance(user_cfg, dict):
            cfg.update(user_cfg)
    return cfg


def read_json(path, default=None):
    if path and os.path.isfile(path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    return default


def write_json(path, data):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, path)
