"""Every stock's recent daily bars in one file, for the live scan engine in the app.

The chart objects hold each stock's whole history, about 500 MB across the market. A live scan needs a year of
sessions of every stock at once, so this file carries only that, once a release (`barHistoryUrl` in the pointer).
Prices are whole steps of 1/10,000 dollar: `c` is each close less the one before it (the first is the price itself),
`o` the open less the close, `h` and `l` the distances beyond the bar's body, `v` the shares traded. A stock that traded
on each of the latest sessions in `days` carries no dates; any other lists its sessions as positions in `days` (`d`).
"""
import gzip
import json

import numpy as np

# The longest rule reads 260 sessions (the RS rating); the rest lets the moving averages settle.
SESSIONS = 300
# A browser that already holds the history and missed up to this many sessions catches up from a file of only these.
RECENT_SESSIONS = 10
PRICE_STEPS = 10_000
# The engine keeps prices as 32-bit integers: a stock above $214,748 (BRK.A) stays on its published row.
LARGEST = 2 ** 31 - 1
PRICES = ('Open', 'High', 'Low', 'Close')


def bar_history(symbols, frame_of, session, sessions=SESSIONS):
    """The file's bytes, for the last `sessions`. `frame_of(symbol)` gives a stock's daily bars through `session`, or None.

    None when no stock qualifies, so the release names no bar files instead of empty ones."""
    frames = {}
    for symbol in symbols:
        frame = frame_of(symbol)
        if frame is None or not len(frame):
            continue
        # Judged on the full window whatever `sessions` is, so both files hold the same stocks.
        frame = frame.tail(SESSIONS)
        # A stock that did not trade on the session cannot be brought forward from it.
        if frame['Date'].iloc[-1].strftime('%Y-%m-%d') != session or frame[list(PRICES)].to_numpy().max() * PRICE_STEPS > LARGEST:
            continue
        frame = frame.tail(sessions)
        frames[symbol] = (frame['Date'].dt.strftime('%Y%m%d').astype(int).to_numpy(), frame)
    if not frames:
        return None
    days = sorted({int(day) for held, _ in frames.values() for day in held})[-sessions:]
    position = {day: at for at, day in enumerate(days)}
    stocks = {}
    for symbol, (held, frame) in frames.items():
        frame = frame[[int(day) in position for day in held]]
        at = [position[int(day)] for day in held if int(day) in position]
        opened, high, low, close = (np.rint(frame[name].to_numpy(dtype=float) * PRICE_STEPS).astype(np.int64) for name in PRICES)
        stocks[symbol] = {
            'c': np.diff(close, prepend=0).tolist(), 'o': (opened - close).tolist(),
            'h': np.maximum(high - np.maximum(opened, close), 0).tolist(), 'l': np.maximum(np.minimum(opened, close) - low, 0).tolist(),
            'v': np.nan_to_num(frame['Volume'].to_numpy(dtype=float)).astype(np.int64).tolist(),
            **({} if at == list(range(len(days) - len(at), len(days))) else {'d': at}),
        }
    payload = {'version': 1, 'asOfDate': session, 'priceSteps': PRICE_STEPS, 'days': days, 'stocks': stocks}
    return gzip.compress(json.dumps(payload, separators=(',', ':')).encode(), compresslevel=9, mtime=0)
