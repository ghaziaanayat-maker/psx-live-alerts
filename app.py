import concurrent.futures
import io
import re
from datetime import datetime, time
from zoneinfo import ZoneInfo
import numpy as np
import pandas as pd
import requests
import streamlit as st
import streamlit.components.v1 as components
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

st.set_page_config(page_title="PSX Live Signal Alerts", layout="centered")

st.title("PSX Live Signal Alerts")
st.caption("Silent background analysis of candles, liquidity, volume & fundamentals — showing only clear signals.")

PKT = ZoneInfo("Asia/Karachi")

def get_market_status():
    now_pkt = datetime.now(PKT)
    weekday = now_pkt.weekday()
    current_time = now_pkt.time()

    if weekday >= 5:
        return False, "Market Closed (Weekend) — Showing signals from the last trading session."

    if weekday == 4:
        morning = time(9, 15) <= current_time <= time(12, 0)
        afternoon = time(14, 30) <= current_time <= time(16, 30)
        if morning or afternoon:
            return True, "Market Open (Friday Session)"
        return False, "Market Closed (Friday Break / After Hours) — Showing last session data."

    if time(9, 15) <= current_time <= time(15, 30):
        return True, "Market Open (Live Trading)"

    return False, "Market Closed (After Hours) — Showing signals from the last trading session."

is_open, status_msg = get_market_status()
if is_open:
    st.success(f"🟢 {status_msg}")
else:
    st.warning(f"🔴 {status_msg}")

auto_scan = st.toggle("Start Live Auto-Alerts (Every 30 Seconds)", value=False)

if "alerted_signals" not in st.session_state:
    st.session_state.alerted_signals = set()

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://psx.com.pk",
}

def play_chime():
    js_code = """
    <script>
        try {
            const ctx = new (window.AudioContext || window.webkitAudioContext)();
            const osc = ctx.createOscillator();
            const gain = ctx.createGain();
            osc.type = 'sine';
            osc.frequency.setValueAtTime(880, ctx.currentTime);
            osc.frequency.setValueAtTime(1100, ctx.currentTime + 0.15);
            gain.gain.setValueAtTime(0.3, ctx.currentTime);
            gain.gain.exponentialRampToValueAtTime(0.01, ctx.currentTime + 0.5);
            osc.connect(gain);
            gain.connect(ctx.destination);
            osc.start();
            osc.stop(ctx.currentTime + 0.5);
        } catch (e) {}
    </script>
    """
    components.html(js_code, height=0)

def fetch_market_watch():
    urls = [
        "https://psx.com.pk",
        "https://psx.com.pk",
    ]
    last_err = ""
    for url in urls:
        try:
            res = requests.get(url, headers=HEADERS, timeout=20, verify=False)
            if res.status_code == 200:
                tables = pd.read_html(io.StringIO(res.text))
                if tables:
                    df = pd.concat(tables, ignore_index=True)
                    df.columns = [str(c).strip().upper() for c in df.columns]
                    if "SCRIP" in df.columns and "SYMBOL" not in df.columns:
                        df = df.rename(columns={"SCRIP": "SYMBOL", "PRICE": "CURRENT"})
                    if "SYMBOL" in df.columns and "CURRENT" in df.columns:
                        return df, None
        except Exception as e:
            last_err = str(e)
    return None, last_err

def check_fundamentals_safe(symbol):
    try:
        url = f"https://psx.com.pk{symbol}"
        res = requests.get(url, headers=HEADERS, timeout=8, verify=False)
        match = re.search(r"P/E Ratio.*?(\d+\.\d+)", res.text, re.S)
        if match:
            pe = float(match.group(1))
            if pe > 35:
                return False
    except Exception:
        pass
    return True

def analyze_stock_silently(row):
    sym = str(row["SYMBOL"]).strip().split()[0]
    curr = row["CURRENT"]
    ldcp = row.get("LDCP", np.nan)
    vol = int(row["VOLUME"])
    change_pct = row.get("CHANGE (%)", ((curr - ldcp) / ldcp * 100) if pd.notna(ldcp) and ldcp else 0.0)

    try:
        intra_url = f"https://psx.com.pk{sym}"
        res = requests.get(intra_url, headers=HEADERS, timeout=10, verify=False).json()
        ticks = res.get("data", [])
        if not ticks or len(ticks) < 80:
            return None

        df_t = pd.DataFrame(ticks, columns=["time", "price", "vol"]).iloc[::-1].reset_index(drop=True)
        prices = df_t["price"].values
        vols = df_t["vol"].values

        if pd.isna(ldcp) or ldcp == 0:
            ldcp = prices[0]
            change_pct = ((curr - ldcp) / ldcp) * 100

        vwap = np.average(prices, weights=vols) if np.sum(vols) > 0 else np.mean(prices)

        df_t["dt"] = pd.to_datetime(df_t["time"], unit="s", utc=True).dt.tz_convert("Asia/Karachi")
        candles = df_t.set_index("dt")["price"].resample("5min").ohlc().dropna()
        if len(candles) < 4:
            return None

        last_session_date = candles.index[-1].strftime("%d %b %Y")
        prev_low = candles["low"].iloc[:-1].min()
        prev_high = candles["high"].iloc[:-1].max()
        last_candle = candles.iloc[-1]

        upper_cap = max(ldcp * 1.10, ldcp + 1.0)
        lower_cap = min(ldcp * 0.90, ldcp - 1.0)

        signal_label = None
        priority = 0

        if curr >= upper_cap * 0.985 and curr >= vwap:
            signal_label = "High Chance of UPPER CAP (Approaching Lock)"
            priority = 5
        elif curr <= lower_cap * 1.015 and curr <= vwap:
            signal_label = "High Chance of LOWER CAP (Heavy Selling)"
            priority = 5
        elif last_candle["low"] < prev_low and curr > prev_low and curr >= vwap:
            signal_label = "Liquidity Sweep Completed (Likely to Reverse Up)"
            priority = 4
        elif curr >= prev_high * 0.996 and curr >= vwap and change_pct > 1.0:
            if curr > prev_high:
                signal_label = "Breaking Out Above Resistance (Bullish Move)"
            else:
                signal_label = "Close to Breakout (Testing Day High)"
            priority = 3
        elif (
            candles["high"].iloc[-1] > candles["high"].iloc[-2]
            and candles["low"].iloc[-1] > candles["low"].iloc[-2]
            and curr > vwap
            and change_pct > 1.2
        ):
            signal_label = "Moving Up (Strong Uptrend Structure)"
            priority = 2

        if not signal_label:
            return None

        if "LOWER CAP" not in signal_label:
            if not check_fundamentals_safe(sym):
                return None

        return {
            "Stock": sym,
            "Price": curr,
            "Change (%)": round(change_pct, 2),
            "Signal": signal_label,
            "Session Date": last_session_date,
            "Priority": priority,
            "Volume": vol,
        }

    except Exception:
        return None

def execute_scan():
    now_str = datetime.now(PKT).strftime("%I:%M:%S %p PKT")
    market_open, _ = get_market_status()

    with st.spinner("Analyzing PSX charts, liquidity & fundamentals..."):
        df, err = fetch_market_watch()
        if df is None:
            st.error(f"PSX Server Blocked/Timeout on Cloud: {err}")
            st.info("Tip: PSX sometimes blocks US/EU cloud servers. Running locally on your laptop bypasses this block.")
            return

        for col in ["LDCP", "OPEN", "HIGH", "LOW", "CURRENT", "VOLUME"]:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col].astype(str).str.replace(",", ""), errors="coerce")

        if "CHANGE (%)" in df.columns:
            df["CHANGE (%)"] = pd.to_numeric(df["CHANGE (%)"].astype(str).str.replace("%", ""), errors="coerce")
        elif "LDCP" in df.columns and "CURRENT" in df.columns:
            df["CHANGE (%)"] = ((df["CURRENT"] - df["LDCP"]) / df["LDCP"]) * 100

        active_df = (
            df.dropna(subset=["CURRENT", "VOLUME"])
            .query("VOLUME >= 100000")
            .sort_values(by="VOLUME", ascending=False)
            .head(80)
        )

        results = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
            futures = [executor.submit(analyze_stock_silently, row) for _, row in active_df.iterrows()]
            for future in concurrent.futures.as_completed(futures):
                res = future.result()
                if res:
                    results.append(res)

        if not results:
            if market_open:
                st.info(f"[{now_str}] Watching live market... No breakout, sweep, or cap alert right now.")
            else:
                st.info(f"[{now_str}] Market is closed. No breakout, sweep, or cap signals found in the last session's data.")
            return

        res_df = pd.DataFrame(results).sort_values(by=["Priority", "Volume"], ascending=[False, False])
        session_date = res_df["Session Date"].iloc[0]

        new_alerts = []
        for _, r in res_df.iterrows():
            alert_key = f"{r['Stock']}_{r['Signal']}_{session_date}"
            if alert_key not in st.session_state.alerted_signals:
                st.session_state.alerted_signals.add(alert_key)
                new_alerts.append(f"{r['Stock']}: {r['Signal']}")

        if new_alerts and market_open:
            play_chime()
            st.toast(new_alerts[0], icon="🚨")
            for alert_msg in new_alerts:
                st.error(f"NEW LIVE ALERT ({now_str}) — {alert_msg}")

        if market_open:
            st.subheader(f"Live Signals ({now_str})")
        else:
            st.subheader(f"Last Trading Session Signals ({session_date})")

        st.dataframe()
