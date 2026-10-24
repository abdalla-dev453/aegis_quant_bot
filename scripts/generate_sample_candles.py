#!/usr/bin/env python3
"""Generate synthetic MT5-format H1 and H4 candle CSVs for strategy backtesting and verification."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd


def generate_candles(
    start_date: str = "2026-01-01",
    num_days: int = 120,
    base_price: float = 1.0850,
    daily_volatility: float = 0.0060,
    output_dir: str = "data/sample",
) -> tuple[Path, Path]:
    """Generate aligned H1 and H4 synthetic candles with realistic geometric Brownian motion and ATR."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    start_dt = datetime.fromisoformat(start_date).replace(tzinfo=timezone.utc)
    total_hours = num_days * 24

    # Generate hourly price path
    np.random.seed(42)
    dt_hours = [start_dt + timedelta(hours=i) for i in range(total_hours)]
    # Filter out weekends (Saturday 00:00 to Sunday 21:00 UTC)
    trading_hours = [
        t for t in dt_hours if not (t.weekday() == 5 or (t.weekday() == 6 and t.hour < 22))
    ]

    n_bars = len(trading_hours)
    hourly_returns = np.random.normal(loc=0.00002, scale=daily_volatility / np.sqrt(24), size=n_bars)
    price_series = base_price * np.exp(np.cumsum(hourly_returns))

    h1_records = []
    for i, t in enumerate(trading_hours):
        p = price_series[i]
        spread = 0.00015
        high = p + abs(np.random.normal(0, spread))
        low = p - abs(np.random.normal(0, spread))
        open_p = p + np.random.normal(0, spread * 0.5)
        close_p = p
        high = max(high, open_p, close_p)
        low = min(low, open_p, close_p)
        h1_records.append({
            "time": t.strftime("%Y-%m-%d %H:%M:%S"),
            "open": round(open_p, 5),
            "high": round(high, 5),
            "low": round(low, 5),
            "close": round(close_p, 5),
        })

    df_h1 = pd.DataFrame(h1_records)
    h1_path = out / "EURUSD_H1_sample.csv"
    df_h1.to_csv(h1_path, index=False)

    # Aggregate to H4
    df_h1["dt"] = pd.to_datetime(df_h1["time"], utc=True)
    df_h1.set_index("dt", inplace=True)
    df_h4 = df_h1.resample("4h", closed="left", label="left").agg({
        "open": "first",
        "high": "max",
        "low": "min",
        "close": "last",
    }).dropna().reset_index()

    df_h4["time"] = df_h4["dt"].dt.strftime("%Y-%m-%d %H:%M:%S")
    df_h4 = df_h4[["time", "open", "high", "low", "close"]]
    h4_path = out / "EURUSD_H4_sample.csv"
    df_h4.to_csv(h4_path, index=False)

    print(f"Generated {len(df_h1)} H1 candles -> {h1_path}")
    print(f"Generated {len(df_h4)} H4 candles -> {h4_path}")
    return h1_path, h4_path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Generate synthetic sample candles for backtesting")
    parser.add_argument("--days", type=int, default=180, help="Number of calendar days")
    parser.add_argument("--out", type=str, default="data/sample", help="Output directory")
    args = parser.parse_args()
    generate_candles(num_days=args.days, output_dir=args.out)
