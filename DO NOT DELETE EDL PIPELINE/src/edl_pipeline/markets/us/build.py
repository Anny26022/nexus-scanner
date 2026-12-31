"""Build the US pipeline root: the same files India's root holds, so India's shared stages run on it unchanged.

    snapshot (one Dhan call) -> screenable universe -> price history (seed, or append the closed session)
    -> benchmark ETFs as indices -> breadth -> per-stock metrics -> stock artifact -> RS ratings

Amounts: US records carry honest dollar fields (`market_cap`, `dollar_volume`). The shared engine reads amounts
from India-named fields (`market_cap_crore`, `rupee_volume`, `daily_rupee_turnover_50_cr`, ...); `engine_amounts`
fills those in this market's amount unit, millions of dollars, and the published snapshot declares that unit.
"""

from __future__ import annotations

import gzip
import json
import os
import shutil
import threading
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from datetime import date, datetime, timedelta
from multiprocessing import get_context
from pathlib import Path

import pandas as pd
import requests

from advanced_metrics_processor import drop_copied_live_snapshot, process_symbol_csv
import build_rs_ratings
from edl_pipeline.breadth.config import load_methodology
from edl_pipeline.breadth.indices import generate_all_index_history
from edl_pipeline.breadth.pipeline import generate_market_breadth
from edl_pipeline.scanner.indicators import indicator_series
from edl_pipeline.transforms.market_breadth import generate_analytics
from ohlcv_utils import symbol_csv_path
from pipeline_utils import resource_path

from .. import UNITED_STATES
from . import calendar, dhan, earnings, fields, filings, finviz, history, news, statements, tradingview, yahoo
from .universe import SCREENABLE, security_type

# Benchmark ETFs stand in for indices; SPY is the market benchmark for RS and breadth.
BENCHMARKS = {'SPY': 'S&P 500 (SPY)', 'QQQ': 'Nasdaq-100 (QQQ)', 'IWM': 'Russell 2000 (IWM)', 'DIA': 'Dow Jones (DIA)'}
BENCHMARK = UNITED_STATES.benchmark
# India's breadth methodology with US floors, in Dhan's US amount unit (millions of dollars).
BREADTH_FLOORS = {'version': 'mbi-xp-v2.2-us', 'minimum_price': 1.0, 'minimum_market_cap_crore': 100.0}
AMOUNT_UNIT = UNITED_STATES.provider_amount_unit
# The processor's metrics the engine reads (its amounts are India's; this market's come from engine_amounts).
METRIC_KEYS = ('as_of_date', 'gap_percent', 'relative_volume_20', 'atr14', 'atr_percent_14', 'adr_percent_20',
               'distance_from_52w_high_percent', 'distance_from_52w_low_percent', 'breakout_above_20d_high',
               'breakout_above_50d_high', 'breakout_above_52w_high', 'is_inside_day', 'sma20', 'sma50', 'sma200')
# Read while building, not by the release.
STATEMENT_HISTORY = 'statement_history.json'
BUILD_ONLY = frozenset({'slug', 'provider_last_trade_ist', 'tradingview_bar', 'tradingview_previous_close', 'tradingview_quarters',
                        'earnings_dates', 'next_earnings_time'})
# TradingView must cover this share of the largest stocks (by market cap) for the release to publish; on 2026-11-22 it
# covered 99% of the top 3,000 (ISIN or ticker). The rest of the market fills from Yahoo, up to MAX_FALLBACKS stocks.
COVERAGE_TOP = 3000
MIN_COVERAGE = 0.98


class SnapshotNotReady(RuntimeError):
    """The snapshot is still trading, or has not yet caught up with the last closed session."""


def _write_json(path: Path, payload, compress: bool = False):
    data = json.dumps(payload, separators=(',', ':'), allow_nan=False, default=str).encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    (path.with_name(path.name + '.gz') if compress else path).write_bytes(gzip.compress(data, mtime=0) if compress else data)


def _compress(path: Path):
    """India's shared readers take the .json.gz artifacts."""
    path.with_name(path.name + '.gz').write_bytes(gzip.compress(path.read_bytes(), mtime=0))


def snapshot_session(rows: list[dict], now: datetime) -> str:
    """The closed session the snapshot holds, or SnapshotNotReady."""
    if calendar.is_us_cash_session(now):
        raise SnapshotNotReady('The US session is still trading; run after the close.')
    session = calendar.last_closed_session(now)
    traded = [datetime.fromisoformat(stamp['provider_last_trade_ist'])
              for stamp in (fields.canonical_row(row) or {} for row in rows) if stamp.get('provider_last_trade_ist')]
    # Most of the market trades every session, so the snapshot's session is the one most rows last traded in; one row
    # stamped later (a bad print, a late correction) must not hold the release back.
    days = Counter(stamp.astimezone(calendar.EASTERN).date() for stamp in traded)
    if not days or days.most_common(1)[0][0] != session:
        held = days.most_common(1)[0][0] if days else None
        raise SnapshotNotReady(f'The snapshot has not caught up with the {session} session (most rows last traded {held}).')
    latest = max(stamp for stamp in traded if stamp.astimezone(calendar.EASTERN).date() == session)
    # A snapshot whose newest trade is from mid-session holds intraday prices, not the close (early closes included).
    closing = datetime.combine(session, calendar.nyse_close(session), calendar.EASTERN) - timedelta(minutes=1)
    if latest < closing:
        raise SnapshotNotReady(f'The snapshot stops before the {session} close (latest trade {latest}).')
    return session.isoformat()


def engine_amounts(record: dict, metrics: dict) -> dict:
    """The shared engine's India-named amount fields, in millions of dollars (see the module docstring)."""
    market_cap = record.get('market_cap')
    return {
        'market_cap_crore': market_cap / AMOUNT_UNIT if market_cap is not None else None,
        # The row engine divides this by ₹1 crore; the publisher restates it in this market's unit.
        'rupee_volume': record.get('dollar_volume'),
        **{f'daily_rupee_turnover_{period}_cr': metrics.get(f'turnover{period}') for period in (20, 50, 100)},
    }


def stock_metrics(path: Path) -> dict:
    """Per-stock technicals from its history, by India's own processor on the NYSE calendar, plus RSI(14)."""
    _symbol, metrics = process_symbol_csv(str(path), calendar.is_nyse_session_day)
    if not metrics:
        return {}
    # The same session series the processor used, so RSI and turnover never count a copied closed-day row.
    frame = pd.read_csv(path)
    frame = drop_copied_live_snapshot(frame.sort_values('Date') if 'Date' in frame.columns else frame,
                                      calendar.is_nyse_session_day)
    result = {key: metrics.get(key) for key in METRIC_KEYS}
    rsi = indicator_series(frame, 'RSI', 14).iloc[-1] if len(frame) > 14 else None
    result['rsi14'] = round(float(rsi), 2) if rsi is not None and pd.notna(rsi) else None
    result['history_high'] = float(frame['High'].max()) if len(frame) else None
    traded = frame['Close'] * frame['Volume']
    for period in (20, 50, 100):
        result[f'turnover{period}'] = round(float(traded.tail(period).mean()) / AMOUNT_UNIT, 4) if len(frame) >= period else None
    return result


def _worker_count(stocks: int, most: int) -> int:
    """Processes for a per-stock computation: 0 (in this process) for a single core, or a build too
    small to repay starting them (even at about 200 stocks, 2026-12-29)."""
    cores = os.cpu_count() or 1
    return min(most, cores) if stocks >= 256 and cores > 1 else 0


def all_stock_metrics(paths: list[Path]) -> list[dict]:
    """`stock_metrics` of every file, in the order given, on every core; in this process if the workers fail."""
    workers = _worker_count(len(paths), 4)
    if workers:
        try:
            with ProcessPoolExecutor(max_workers=workers, mp_context=get_context('spawn')) as pool:
                return list(pool.map(stock_metrics, paths, chunksize=16))
        except (OSError, NotImplementedError, BrokenProcessPool) as error:
            print(f'Metrics pool unavailable ({error}); continuing in one process.', flush=True)
    return [stock_metrics(path) for path in paths]


def write_breadth(root: Path, rows: list[dict], generated_at: str):
    """The index histories and market breadth, from the stored price histories alone."""
    _write_json(root / 'mainboard_scanx_data.json', rows)
    methodology_path = root / 'breadth_methodology.json'
    _write_json(methodology_path, {**json.loads(resource_path('breadth_methodology.json').read_text()), **BREADTH_FLOORS})
    methodology = load_methodology(methodology_path)
    generate_all_index_history(
        index_rows=[{'Symbol': symbol, 'IndexName': name} for symbol, name in BENCHMARKS.items()],
        indices_dir=root / 'indices_ohlcv_data', output_path=root / 'all_indices_history_v2.json',
        output_sessions=methodology.output_sessions, rounding_digits=methodology.rounding_digits, generated_at=generated_at)
    generate_market_breadth(
        universe_rows=rows, ohlcv_dir=root / 'ohlcv_data', index_csv=root / 'indices_ohlcv_data' / f'{BENCHMARK}.csv',
        methodology=methodology, output_path=root / 'market_breadth_v2.json', snapshot_path=root / 'breadth_universe_snapshot.json',
        generated_at=generated_at, preparation_workers=_worker_count(len(rows), 3))
    for name in ('all_indices_history_v2.json', 'market_breadth_v2.json'):
        _compress(root / name)


def stock_record(record: dict, metrics: dict, session: str, thematic: dict | None = None,
                 ownership: dict | None = None) -> dict:
    """The canonical record the shared engine and publisher read."""
    aligned = metrics.get('as_of_date') == session
    # TradingView's all-time high and percent from ATH; falls back to stored history only when TradingView is missing.
    high, close, stored_high = record.get('all_time_high'), record.get('close'), metrics.get('history_high')
    if high is None:
        high = stored_high
        percent_from_ath = (1 - close / high) * 100 if high and close else None
    else:
        percent_from_ath = record.get('percent_from_ath')
    thematic = thematic or {}
    ownership = ownership or {}
    news_feed = thematic.get('news_feed') or record.get('news_feed') or []
    insider_activity = thematic.get('insider_activity') or record.get('insider_activity') or []

    def owned(key):
        # 0 is a real reading (no short interest, no insider holding), so only a missing value falls back.
        value = ownership.get(key)
        return value if value is not None else record.get(key)

    short_float, short_ratio = owned('short_float_percent'), owned('short_ratio')
    insider_own, inst_own = owned('insider_own_percent'), owned('institutional_own_percent')
    insider_trans, inst_trans = owned('insider_trans_percent'), owned('institutional_trans_percent')
    return {
        **{key: value for key, value in record.items() if key not in BUILD_ONLY},
        **{key: value for key, value in metrics.items() if not key.startswith('turnover') and key != 'history_high'},
        **engine_amounts(record, metrics),
        'schema_version': '3.0', 'industry': record.get('industry'), 'listing_board': 'MAINBOARD', 'is_sme': False, 'listing_series': None,
        'default_screener_eligible': True, 'index_memberships': record.get('index_memberships') or [],
        'event_markers': [], 'recent_announcements': [],
        'news_feed': news_feed, 'insider_activity': insider_activity,
        'short_float_percent': short_float, 'short_ratio': short_ratio,
        'insider_own_percent': insider_own, 'institutional_own_percent': inst_own,
        'insider_trans_percent': insider_trans, 'institutional_trans_percent': inst_trans,
        'as_of_date': session if aligned else metrics.get('as_of_date'),
        'all_time_high': high, 'percent_from_ath': percent_from_ath,
        # The engine reads both of India's names for these two returns.
        'return_1m': record.get('perf_1m'), 'return_1y': record.get('perf_12m'),
    }


# Yahoo served 11 full histories a second at 8 in parallel without refusing any (2026-11-22): paced at about 8.
YAHOO_INTERVAL = 0.12
# A stock Yahoo had no bars for (mostly listings Dhan still carries that stopped trading) is not asked again for this long.
YAHOO_EMPTY_DAYS = 7
YAHOO_EMPTY = '.yahoo_empty.json'


# A line every PROGRESS_EVERY stocks while histories update: a cold run spends most of its time there.
PROGRESS_EVERY = 500


def _progress(started: float, text: str):
    """One progress line, with the minutes and seconds since the build started (the step prints nothing else)."""
    minutes, seconds = divmod(int(time.monotonic() - started), 60)
    print(f'[{minutes:02d}:{seconds:02d}] {text}', flush=True)


def update_histories(records: list[dict], directory: Path, session: str, *, interval: float, workers: int,
                     started: float | None = None) -> dict:
    """Bring every file up to the session: TradingView's bar where it joins, else Yahoo's recent bars or a full fetch.

    Yahoo and Dhan are separate servers: Dhan paced at `interval`, Yahoo at YAHOO_INTERVAL (or `interval`, if lower).
    A Yahoo rate limit stops only Yahoo (full fetches then seed from Dhan, reported as `yahoo_throttled`); a Dhan rate
    limit stops every full fetch (`throttled`). A stock whose recent bars Yahoo did not have is remembered in the
    folder's YAHOO_EMPTY file and not asked again for YAHOO_EMPTY_DAYS (it travels with the folder in R2).
    """
    pacer, stopped, counts, lock = dhan.Pacer(interval), threading.Event(), {}, threading.Lock()
    yahoo_pacer, yahoo_stopped = dhan.Pacer(min(interval, YAHOO_INTERVAL)), threading.Event()
    empty_path = directory / YAHOO_EMPTY
    try:
        empty = json.loads(empty_path.read_text())
    except (OSError, ValueError):
        empty = {}
    cutoff = (date.fromisoformat(session) - timedelta(days=YAHOO_EMPTY_DAYS)).isoformat()
    empty = {symbol: day for symbol, day in empty.items() if day > cutoff}

    def paced_post(url, payload):
        if stopped.is_set():  # no wait for a request that will not be sent
            raise dhan.Throttled('stopped after an earlier rate limit')
        pacer.wait()
        if stopped.is_set():  # another worker hit the limit while this one waited its turn
            raise dhan.Throttled('stopped after an earlier rate limit')
        return dhan.post(url, payload)

    def paced_get(*args, **kwargs):
        yahoo_pacer.wait()
        return requests.get(*args, **kwargs)

    def yahoo_fetch(symbol, **kwargs):
        if yahoo_stopped.is_set():
            return []
        try:
            return yahoo.fetch_history(symbol, get=paced_get, **kwargs)
        except yahoo.Throttled:
            yahoo_stopped.set()
            return []

    def fetch(symbol, security_id, exchange):
        # After a Dhan rate limit Yahoo is still tried; only the Dhan leg is refused (paced_post).
        try:
            # Paced per request: an unknown listing exchange tries NYSE, then NASDAQ.
            return history.fetch_full(symbol, security_id, exchange, post=paced_post, yahoo_fetch=yahoo_fetch)
        except dhan.Throttled as error:
            with lock:  # the first refusal says why (403 or 429, and the host); the rest are not sent
                if not stopped.is_set():
                    print(f'  Dhan history refused at {symbol}: {error}', flush=True)
                stopped.set()
            return []

    def recent(symbol, start, *, remember):
        # Only a stock without TradingView's bar is skipped or remembered: one that is merely behind (or covered again)
        # still needs Yahoo to fill its gap.
        if remember and symbol in empty:
            return []
        outcome = {}
        bars = history.fetch_recent(symbol, start, yahoo_fetch=lambda name, **kwargs: yahoo_fetch(name, outcome=outcome, **kwargs))
        # Remembered only when Yahoo really answered with nothing (no bars, or no such ticker), never after a network
        # error, an HTTP failure or a rate limit, which also come back as no bars.
        if remember and not bars and outcome.get('answered'):
            with lock:
                empty[symbol] = session
        return bars

    def one(record):
        try:
            remember = not record.get('tradingview_bar')
            status = history.update(record, directory, session, fetch=fetch,
                                    recent=lambda symbol, start: recent(symbol, start, remember=remember))
        except Exception as error:  # one stock's history must not stop the market
            print(f"  history {record['symbol']}: {error}", flush=True)
            status = 'failed'
        with lock:
            counts[status] = counts.get(status, 0) + 1
            done = sum(counts.values())
            if started is not None and (done % PROGRESS_EVERY == 0 or done == len(records)):
                _progress(started, f'history {done}/{len(records)}: ' + ', '.join(f'{name} {count}' for name, count in sorted(counts.items())))

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(one, records))
    directory.mkdir(parents=True, exist_ok=True)
    empty_path.write_text(json.dumps(empty, sort_keys=True))
    return {**counts, 'throttled': stopped.is_set(), 'yahoo_throttled': yahoo_stopped.is_set(), 'yahoo_empty': len(empty)}


def _apply_tradingview_prices(records: list[dict]) -> None:
    """Replace stale Dhan midday snapshot quotes with TradingView's official session bar."""
    for record in records:
        bar = record.get('tradingview_bar')
        if not bar:
            continue
        close, volume = bar['close'], bar['volume']
        prev = record.get('tradingview_previous_close')
        record.update({
            'open': bar['open'], 'high': bar['high'], 'low': bar['low'], 'close': close,
            'volume': volume, 'dollar_volume': close * volume,
            'previous_close': prev if prev and prev > 0 else None,
            'change_percent': (close - prev) / prev * 100 if prev and prev > 0 else None,
            'percent_from_ath': (1 - close / record['all_time_high']) * 100
            if record.get('all_time_high') and close else record.get('percent_from_ath'),
        })


def build(root: Path, now: datetime | None = None, *, interval: float = 0.25, workers: int = 8, limit: int | None = None,
          page_budget: float = 1200) -> dict:
    """Write the US root for the last closed session; returns a run report."""
    now = calendar.us_now(now)  # aware (a naive time means New York), as the page cache's times are
    started = time.monotonic()
    stock_rows, etf_rows = dhan.fetch_universe('stock'), dhan.fetch_universe('etf')
    dhan_stale_error: SnapshotNotReady | None = None
    try:
        session = snapshot_session(stock_rows, now)
    except SnapshotNotReady as error:
        if calendar.is_us_cash_session(now):
            raise
        dhan_stale_error = error
        session = calendar.last_closed_session(now).isoformat()
    rows = [row for row in stock_rows if security_type(row.get('Sym') or '', row.get('DispSym'), row.get('Sector')) in SCREENABLE]
    if limit is not None:
        if limit < 0:
            raise ValueError(f'limit must be non-negative, got {limit}')
        rows = rows[:limit]
    records = [record for record in map(fields.canonical_row, rows) if record]
    benchmarks = [record for record in map(fields.canonical_row, etf_rows) if record and record['symbol'] in BENCHMARKS]

    report = {'session': session, 'screenable': len(records), 'listed': len(stock_rows)}
    _progress(started, f'stock list: {len(stock_rows)} listed, {len(records)} screenable, session {session}')
    report['tradingview'] = tradingview.enrich(records, session, benchmarks=benchmarks)
    _progress(started, f"TradingView: {report['tradingview'].get('matched')} matched" +
              (f", error {report['tradingview']['error']}" if report['tradingview'].get('error') else ''))
    if dhan_stale_error is not None:
        tv_bars = sum(bool(record.get('tradingview_bar')) for record in records)
        if report['tradingview'].get('error') or (records and tv_bars < len(records) * tradingview.MIN_MATCHED_SHARE):
            raise dhan_stale_error
        _apply_tradingview_prices(records)
        _progress(started, f'Dhan snapshot lagged ({dhan_stale_error}); using TradingView {session} close ({tv_bars}/{len(records)} bars)')
    # Past report dates and the upcoming calendar (earnings.py); without Earnings Pulse, TradingView's alone.
    pulse = earnings.load_pulse(root)
    report['earnings'] = {**earnings.report_dates(records, pulse), **({'error': pulse['error']} if pulse.get('error') else {})}
    _progress(started, f"earnings dates: {report['earnings']}")
    largest = sorted((record for record in records if record.get('market_cap')), key=lambda record: -record['market_cap'])[:COVERAGE_TOP]
    covered = sum('tradingview_snapshot' in record for record in largest)
    report['tradingview']['top_coverage'] = round(covered / len(largest), 4) if largest else None
    # Stocks whose history comes from elsewhere today (Yahoo's fill, or a full fetch on a cold cache).
    report['tradingview']['without_bar'] = sum(not record.get('tradingview_bar') for record in records)
    if largest and covered < len(largest) * MIN_COVERAGE and not report['tradingview'].get('error'):
        report['tradingview']['error'] = f'TradingView covered {covered} of the {len(largest)} largest stocks'
    # Stock pages (dhan.co) and price history (Dhan's ticks host) are separate servers, each with its own pace, so they
    # are fetched side by side: neither server sees more requests than before, and a cold run takes half the time.
    # After TradingView: a company that has reported since its page was read is read again.
    # News comes from a third Dhan server (news-live) and filings from SEC EDGAR, so they are fetched beside them too.
    _progress(started, 'fetching price history, stock pages, news and SEC filings side by side')
    with ThreadPoolExecutor(max_workers=3) as side:
        pages = side.submit(statements.refresh_pages, records, root, now, budget_seconds=page_budget)
        articles = side.submit(news.refresh, records, root)
        sec = side.submit(filings.refresh, records, root, now)
        # Each fetch reports when it finishes, not when the build reads its result.
        for name, future in (('stock pages', pages), ('news', articles), ('SEC filings', sec)):
            future.add_done_callback(lambda done, name=name: _progress(
                started, f'{name} failed: {done.exception()!r}' if done.exception() else f'{name} done: {done.result()}'))
        report['history'] = update_histories(records, root / 'ohlcv_data', session, interval=interval, workers=workers,
                                             started=started)
        report['benchmarks'] = update_histories(benchmarks, root / 'indices_ohlcv_data', session, interval=interval, workers=1)
        _progress(started, f"benchmarks done: {report['benchmarks']}; building breadth")
        # Breadth reads only the histories, now complete, so it need not wait for the news and page fetches.
        write_breadth(root, rows, now.isoformat())
        _progress(started, 'breadth done')
        report['stock_pages'] = pages.result()
        report['news'] = articles.result()
        report['filings'] = sec.result()
    # EDGAR's results releases (8-K item 2.02) date the quarters Earnings Pulse's four do not reach.
    for record in records:
        record['earnings_dates'] = sorted(set(record.get('earnings_dates') or []) | set(filings.result_dates(root, record['symbol'])))
    # Every benchmark must reach the session: one missing from the ETF list, or a refetch that ended a session early,
    # leaves RS, breadth and rotation on a partial benchmark set even when no update reported a failure.
    report['benchmarks_behind'] = sorted(
        symbol for symbol in BENCHMARKS
        if (history.read_bars(symbol_csv_path(root / 'indices_ohlcv_data', symbol)) or [{'date': ''}])[-1]['date'] < session)
    quarterly, histories = [], {}
    report['statements'] = statements.enrich(records, root, quarterly, histories)
    _progress(started, 'statements done; computing each stock\'s metrics')

    thematic_universe = finviz.load_thematic_universe(root / 'us_thematic_universe.json')
    if not thematic_universe:
        thematic_universe = finviz.load_thematic_universe(Path(__file__).parents[4] / 'us_thematic_universe.json')
    ownership_universe = finviz.load_ownership_universe(root / 'us_ownership_universe.json')
    if not ownership_universe:
        ownership_universe = finviz.load_ownership_universe(Path(__file__).parents[4] / 'us_ownership_universe.json')
    stored = [(record, path) for record in records if (path := symbol_csv_path(root / 'ohlcv_data', record['symbol'])).exists()]
    stocks = [stock_record(record, metrics, session,
                           thematic=thematic_universe.get(record['symbol']),
                           ownership=ownership_universe.get(record['symbol']))
              for (record, _), metrics in zip(stored, all_stock_metrics([path for _, path in stored]))]
    _write_json(root / 'all_stocks_fundamental_analysis.json', stocks, compress=True)
    # Sector and industry breadth (the Market page), by India's own function; it reads India's display columns.
    analytics = generate_analytics([{**stock, 'Sector': stock.get('sector'), 'Basic Industry': stock.get('industry'),
                                     '% from 52W High': stock.get('distance_from_52w_high_percent')}
                                    for stock in stocks if stock['as_of_date'] == session])
    _write_json(root / 'sector_analytics.json', analytics, compress=True)
    report['sectors'] = len(analytics['sectors'])
    report['stocks'] = len(stocks)
    report['aligned'] = sum(stock['as_of_date'] == session for stock in stocks)
    _progress(started, f"metrics done: {len(stocks)} stocks, {report['aligned']} at the session; RS ratings next")
    report['rs_ratings'] = build_rs_ratings.main(root, f'{BENCHMARK}.csv', BENCHMARKS[BENCHMARK])
    # India's quarterly history file, from the trusted Dhan pages; the IPO file stays empty for the US. Pages are
    # trusted against TradingView's figures, so without them a ledger would come out empty: the last one is kept.
    if not report['tradingview'].get('error'):
        _write_json(root / 'quarterly_financial_history.json', {
            'source': 'TradingView US scanner (verified quarters) and Dhan US stock pages (trusted income statements)',
            'coverage': {'records': len(quarterly)}, 'records': quarterly}, compress=True)
        _write_json(root / earnings.CALENDAR, earnings.calendar(records, pulse, session, now.isoformat()), compress=True)
        # Each stock's annual income, balance-sheet and cash-flow history (statements.statement_history), by symbol.
        _write_json(root / STATEMENT_HISTORY, {'amount_unit': 'USD_MILLION', 'stocks': histories}, compress=True)
    # India's filing history from the cached EDGAR filings: build_chart_artifacts publishes it as chart announcements.
    _write_json(root / filings.HISTORY, filings.history(records, root, now.isoformat()), compress=True)
    report['quarterly_rows'] = len(quarterly)
    _write_json(root / 'ipo_screener.json', {'records': []}, compress=True)
    # Every listing, not only the screenable stocks: watchlists and journals hold ETFs and other share classes too.
    _write_json(root / 'dhan_ids.json', dhan.live_ids(etf_rows, stock_rows), compress=True)
    _progress(started, 'build done')
    return report


def reset(root: Path):
    """Remove a root's generated files but keep its price history, stock pages and filings (the expensive parts)."""
    for path in root.iterdir() if root.exists() else []:
        if path.name not in {'ohlcv_data', 'indices_ohlcv_data', 'stock_pages', filings.DIRECTORY}:
            shutil.rmtree(path) if path.is_dir() else path.unlink()
