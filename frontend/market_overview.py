"""Compact market overview (breadth, sectors, key indices) for one published session."""
import csv
import gzip
import json
import math
from pathlib import Path

MARKET_OVERVIEW_VERSION = 1
# A year of sessions, so the market page can chart 1Y and judge each remark against its own history.
BREADTH_SESSIONS = 250
INDEX_SESSIONS = 60
MIN_SECTOR_STOCKS = 3

BREADTH_FIELDS = (
    'advances', 'declines', 'unchanged', 'up_4', 'down_4',
    'above_10_pct', 'above_20_pct', 'above_50_pct', 'above_200_pct',
    'new_52w_high', 'new_52w_low', 'nnh_52w', 'net_breadth', 'index_change_pct',
    # 21-session highs and lows, 20-day breakouts and how they resolved five sessions later, and each trend stage's count.
    'new_monthly_high', 'new_monthly_low', 'breakout_20d', 'breakout_resolved_5d', 'breakout_held_5d',
    'stage_1', 'stage_2', 'stage_3', 'stage_4',
)
SECTOR_FIELDS = (
    'stock_count', 'above_sma20_percent', 'above_sma50_percent', 'above_sma200_percent', 'near_52w_high_5_percent',
)
# A year of closes the market page charts against (Nifty 500 behind each breadth chart; large, mid and small caps
# side by side) and reads for small caps' stretch from their 50-day average.
HISTORY_INDICES = ('NIFTY', 'NIFTY 500', 'NIFTY MIDCAP 150', 'NIFTY SMALLCAP 250', 'NIFTY SMALLCAP 100')
# Benchmarks shown as index cards, in display order.
KEY_INDICES = (
    'NIFTY', 'SENSEX', 'BANKNIFTY', 'NIFTY 500', 'NIFTY MIDCAP 150', 'NIFTY SMALLCAP 250', 'NIFTY MIDSMALLCAP 400', 'FINNIFTY',
)


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def _load(source_bytes, name):
    raw = source_bytes.get(name)
    return json.loads(gzip.decompress(raw)) if raw is not None else None


def _breadth(payload, session):
    records = [r for r in (payload or {}).get('records', []) if isinstance(r, dict) and str(r.get('date', '')) <= session]
    return [{'date': r['date'], **{field: _number(r.get(field)) for field in BREADTH_FIELDS}} for r in records[-BREADTH_SESSIONS:]]


def _sectors(payload):
    sectors = []
    for sector in (payload or {}).get('sectors', []):
        if not isinstance(sector, dict) or not isinstance(sector.get('name'), str):
            continue
        row = {'name': sector['name'], **{field: _number(sector.get(field)) for field in SECTOR_FIELDS}}
        if (row['stock_count'] or 0) >= MIN_SECTOR_STOCKS:
            sectors.append(row)
    return sorted(sectors, key=lambda s: (-(s['above_sma50_percent'] or 0), s['name']))


def _indices(payload, session, key_indices=KEY_INDICES):
    by_symbol = {i.get('symbol'): i for i in (payload or {}).get('indices', []) if isinstance(i, dict)}
    cards = []
    for symbol in key_indices:
        index = by_symbol.get(symbol)
        if not index:
            continue
        records = [r for r in index.get('records', []) if isinstance(r, dict) and str(r.get('date', '')) <= session
                   and _number(r.get('close')) is not None]
        if len(records) < 2:
            continue
        last, previous = records[-1]['close'], records[-2]['close']
        cards.append({
            'symbol': symbol,
            'name': index.get('name') or symbol,
            'date': records[-1]['date'],
            'close': last,
            'changePct': round((last - previous) / previous * 100, 4) if previous else None,
            'series': [r['close'] for r in records[-INDEX_SESSIONS:]],
        })
    return cards


def _index_history(payload, session, symbols=HISTORY_INDICES):
    by_symbol = {i.get('symbol'): i for i in (payload or {}).get('indices', []) if isinstance(i, dict)}
    history = {}
    for symbol in symbols:
        closes = [r['close'] for r in (by_symbol.get(symbol) or {}).get('records', [])
                  if isinstance(r, dict) and str(r.get('date', '')) <= session and _number(r.get('close')) is not None]
        if closes:
            history[symbol] = closes[-BREADTH_SESSIONS:]
    return history


def market_overview(source_bytes, session, key_indices=KEY_INDICES):
    """Return the overview payload, or None when the pipeline produced no breadth data. `key_indices` are the index
    cards, in display order (India's by default)."""
    breadth = _breadth(_load(source_bytes, 'market_breadth_v2.json.gz'), session)
    if not breadth:
        return None
    indices = _load(source_bytes, 'all_indices_history_v2.json.gz')
    return {
        'schemaVersion': MARKET_OVERVIEW_VERSION,
        'asOfDate': session,
        'breadth': breadth,
        'sectors': _sectors(_load(source_bytes, 'sector_analytics.json.gz')),
        'indices': _indices(indices, session, key_indices),
        'indexHistory': _index_history(indices, session),
    }


BENCHMARK_SYMBOL = 'NIFTY'
BENCHMARK_VERSION = 1


def _csv_closes(path):
    closes = {}
    try:
        with open(path, newline='') as handle:
            for row in csv.DictReader(handle):
                close = _number(_float(row.get('Close')))
                if row.get('Date') and close is not None:
                    closes[row['Date'][:10]] = close
    except OSError:
        return {}
    return closes


def _float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def index_closes(root, source_bytes, symbol, session, csv_name=None):
    """An index's daily closes up to the session: long CSV history, refreshed by the index snapshot."""
    closes = _csv_closes(Path(root) / 'indices_ohlcv_data' / f'{csv_name or symbol}.csv')
    history = _load(source_bytes, 'all_indices_history_v2.json.gz') or {}
    index = next((i for i in history.get('indices', []) if isinstance(i, dict) and i.get('symbol') == symbol), None)
    for record in (index or {}).get('records', []):
        close = _number(record.get('close')) if isinstance(record, dict) else None
        if close is not None and isinstance(record.get('date'), str):
            closes[record['date']] = close
    return [[date, closes[date]] for date in sorted(closes) if date <= session], index


def benchmark_series(root, source_bytes, session, symbol=BENCHMARK_SYMBOL, name='Nifty 50'):
    """The market benchmark's daily closes up to the session (Nifty 50; SPY for the US)."""
    records, index = index_closes(root, source_bytes, symbol, session)
    if len(records) < 2:
        return None
    return {'schemaVersion': BENCHMARK_VERSION, 'symbol': symbol, 'name': (index or {}).get('name') or name,
            'asOfDate': session, 'records': records}
