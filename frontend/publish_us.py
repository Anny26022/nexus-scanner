"""Publish one US scanner release: India's row engine on the US root, released under /data/us/.

The rows, technicals, presets and packed format are India's (publish_snapshot.stock_rows), so the app reads a US
release with the code it reads India's with. What differs is declared in the pointer and the context:

- amounts are in millions of dollars (`amountUnit`), filled into the engine's India-named fields by
  edl_pipeline.markets.us.build, and preset floors are US ones (US_ELIGIBILITY);
- SPY is the market benchmark, so it answers the engine's market-benchmark key;
- no F&O, delivery or price-band history: those are Indian sources. Rotation groups are sectors, industries and
  Finviz themes; the Market page's index cards are the benchmark ETFs;
- each session is archived as India's is, in the US layout: `snapshots/us/<date>.json.gz`, listed in
  `us/sessions.json` (the file the historical backfill extends), so the date picker can go back.

The release files are content-addressed and live beside India's (`releases/<rev>/`); only the pointer differs:
`site/data/us/current.json`, served at /data/us/current.json. India's current.json is never written here.
"""
import gzip
from datetime import date, timedelta
import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import scanner_bridge as bridge
from chart_patterns import add_chart_patterns
from scanner_cache import ScannerCache
from packed_snapshot import pack_snapshot
from publish_snapshot import OUTPUT, stock_rows, write_json
from earnings_signals import merge_results_dates, next_results, pulse_dates
from session_history import register_session
from public_payload import public
from market_overview import benchmark_series, index_closes, market_overview
from etf_snapshot import build_etf_snapshot, prune_etf_snapshots
import rotation_history
import build_chart_artifacts
from bar_history import RECENT_SESSIONS, bar_history
from site_data import POINTER_PREFIX, US_SESSIONS, enabled, stored_pointers, upload_pointer, upload_revision
from chart_publication import ROTATION_PREFIX, R2Store, chart_revision, charts_enabled, file_digest, missing_r2_settings
from edl_pipeline.scanner.presets import list_presets
from edl_pipeline.markets import UNITED_STATES
from edl_pipeline.markets.us.tradingview import API_URL as TRADINGVIEW_US
from edl_pipeline.markets.us.calendar import sessions_after
from edl_pipeline.markets.us import finviz
from edl_pipeline.markets.us.earnings import load_pulse

POINTER = 'us/current.json'
# The Market page's index cards: the benchmark ETFs the US root keeps as its indices, in display order.
KEY_INDICES = ('SPY', 'QQQ', 'DIA', 'IWM')
# The Rotation page: benchmark ETFs by code (the code of the universe each measures), the US index memberships as
# stock universes (the Russell 1000 is the core shard most views load), and US floors for a group composite member:
# $300M market cap and $2M a day of 30-session turnover.
ROTATION_BENCHMARKS = {'SPX': 'SPY', 'NDX': 'QQQ', 'DJI': 'DIA', 'RUT': 'IWM'}
# The Charts page: every stock's chart, and the benchmark ETFs' (the watchlist's Indexes), as India's content-addressed
# objects in the shared objects/ prefix; the US keeps its own record of verified objects.
CHART_INDEXES = ('SPY', 'QQQ', 'DIA', 'IWM')
US_INVENTORY = 'verified-objects/us-current.txt'
# How long a release keeps its bar history files: past the live one's day, for tabs and caches a release behind or a rollback.
BAR_HISTORY_DAYS = 5
# India's chart directory fields that US stocks carry (F&O, surveillance, series and circuit bands are India's).
CHART_DIRECTORY_FIELDS = ('symbol', 'name', 'close', 'changePct', 'marketCapCrore', 'freeFloatPct', 'sector', 'industry', 'listingDate')
US_ROTATION = rotation_history.RotationMarket(
    benchmarks={'SPX': 'S&P 500 (SPY)', 'NDX': 'Nasdaq-100 (QQQ)', 'DJI': 'Dow 30 (DIA)', 'RUT': 'Russell 2000 (IWM)',
                'EW': 'Equal-weight market'},
    primary='SPX',
    universes={'SPX': 'S&P 500', 'NDX': 'NASDAQ 100', 'DJI': 'DOW JONES 30', 'R1K': 'RUSSELL 1000', 'RUT': 'RUSSELL 2000'},
    core='R1K', min_market_cap=300.0, min_turnover30=2.0, market=UNITED_STATES.id)


def chart_objects(root, session):
    """Build the US chart objects with India's builder; returns the chart folder and its validated revision."""
    # A benchmark without history is left out rather than published as an empty chart.
    histories = {symbol: path for symbol in CHART_INDEXES
                 if (path := root / 'indices_ohlcv_data' / f'{symbol}.csv').is_file() and path.stat().st_size > 0}
    # The announcement cache is not part of the state carried between runs (tools/us_state.py), so none is written.
    if build_chart_artifacts.main(root, histories, cache_announcements=False) != 0:
        raise RuntimeError('US chart objects were not built')
    chart_root = root / 'chart_artifacts'
    return chart_root, chart_revision(chart_root, session)


def theme_subthemes(catalog_path):
    """Theme label -> its sub-theme labels, from the Finviz theme catalog; empty when the catalog is absent."""
    if not catalog_path or not catalog_path.is_file():
        return {}
    catalog = json.loads(catalog_path.read_text(encoding='utf-8'))
    return {theme['label']: {sub['label'] for sub in theme.get('subthemes', [])} for theme in catalog.get('themes', [])}


def build_us_taxonomy(rows, session, thematic_path=None):
    """Construct standard ThemeClassification payload from Finviz thematic data for the US market."""
    thematic_data = finviz.load_thematic_universe(thematic_path) if thematic_path and thematic_path.is_file() else {}
    subthemes_of = theme_subthemes(thematic_path.parent / 'us_theme_catalog.json' if thematic_path else None)
    records, unmapped = {}, []
    for row in rows:
        sym = row['symbol']
        info = thematic_data.get(sym)
        if info:
            primary = info.get('primary_theme') or (info.get('themes') or [None])[0]
            themes = info.get('themes', [])
            subthemes = info.get('subthemes', [])
            # One sub-industry per stock (the shared classification contract): the first sub-theme of the stock's
            # primary theme, so the pair is consistent; other sub-themes stay in the thematic universe.
            own = [sub for sub in subthemes if sub in subthemes_of.get(primary, ())]
            sub_industry = (own or subthemes or [None])[0]
            memberships = {t: 'curated-rule' for t in themes if t}
            records[sym] = {
                'theme': primary,
                'block': None,
                'macro': None,
                'industry': row.get('industry'),
                'subIndustry': sub_industry,
                'memberships': memberships,
                'aliases': [],
                'mappingConfidence': 'source' if primary else None,
                'mappingEvidenceUrl': f'https://finviz.com/quote.ashx?t={sym}',
                'issuerOverlay': None,
            }
        else:
            records[sym] = {
                'theme': None,
                'block': None,
                'macro': None,
                'industry': row.get('industry'),
                'subIndustry': None,
                'memberships': {},
                'aliases': [],
                'mappingConfidence': None,
                'mappingEvidenceUrl': None,
                'issuerOverlay': None,
            }
            unmapped.append(sym)

    version = hashlib.sha256(json.dumps(records, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return {
        'schemaVersion': 1,
        'version': version,
        'asOfDate': session,
        'source': 'Finviz Thematic Classification',
        'records': records,
        'coverage': {'total': len(records), 'mapped': len(records) - len(unmapped), 'unmapped': unmapped},
    }


def rotation_objects(root, cache, rows, source_bytes, session, objects, taxonomy=None):
    """The Rotation page's price history for the US release, as India's: content-addressed objects in `objects`;
    returns the index hash. Groups are sectors, industries, sub-industries, and themes. The advanced
    membership ledger is staged next to the carried one and replaces it once the release is published."""
    def closes(symbol):
        frame = cache.frame(root, symbol, session)
        if frame is None or frame.empty:
            return []
        return list(zip(frame['Date'].dt.strftime('%Y-%m-%d'), frame['Close'].astype(float)))
    benchmarks = {code: index_closes(root, source_bytes, symbol, session, csv_name=symbol)[0]
                  for code, symbol in ROTATION_BENCHMARKS.items()}
    # Dated group memberships, carried between runs with the price history (us_daily_refresh.yml).
    ledger_path = root / rotation_history.LEDGER_NAME
    ledger = json.loads(gzip.decompress(ledger_path.read_bytes())) if ledger_path.exists() else None
    taxonomy_records = taxonomy.get('records', {}) if taxonomy else {}
    index, shards, ledger = rotation_history.build(session, rows, closes, benchmarks, taxonomy_records, ledger, market=US_ROTATION)
    digest = rotation_history.write_objects(objects, index, shards)
    ledger_path.with_name(ledger_path.name + '.tmp').write_bytes(
        gzip.compress(json.dumps(ledger, separators=(',', ':'), sort_keys=True).encode(), mtime=0))
    return digest
# The engine's market-benchmark key (snapshot technicals' relative strength and RS new highs).
MARKET_BENCHMARK_KEY = 'NIFTY_50'
# Preset floors in this market's units: $300M market cap, a $5 close, $2M a day of 50-session turnover.
US_ELIGIBILITY = {'minMarketCapCr': 300, 'minPrice': 5, 'minTurnoverCr': 2}
CODE_FILES = ('publish_us.py', 'publish_snapshot.py', 'market_overview.py', 'rotation_history.py', 'scanner_bridge.py', 'packed_snapshot.py', 'snapshot_technicals.py',
              'public_payload.py', 'etf_snapshot.py', 'src/data/snapshotTechnicals.json', 'src/data/presetEligibility.json', 'chart_patterns.py', 'src/patterns/chartPatterns.ts', 'bar_history.py')


def us_context(root):
    context = bridge._load_context(root)
    session = context.get('financial_history_as_of')
    if not session:
        raise RuntimeError('The US root has no breadth session; run edl_pipeline.markets.us.build first.')
    benchmark = context['benchmarks'].get(UNITED_STATES.benchmark)
    if benchmark is None:
        raise RuntimeError(f'The US root has no {UNITED_STATES.benchmark} history.')
    context['benchmarks'][MARKET_BENCHMARK_KEY] = benchmark
    context['amount_unit'] = UNITED_STATES.provider_amount_unit
    context['tradingview'] = (TRADINGVIEW_US, UNITED_STATES.currency)
    return context, session


def listing_age(row, stock, session):
    """Listing age in NYSE sessions. The engine counts the stored history, which here starts in 2021, and so leaves
    an older listing without one; the NYSE calendar counts every session since the listing."""
    listed = stock.get('listing_date')
    if row['metrics'].get('LISTING_AGE_DAYS') is None and listed and row.get('historyAligned'):
        row['metrics']['LISTING_AGE_DAYS'] = sessions_after(date.fromisoformat(listed[:10]), date.fromisoformat(session))


# US fields the row engine does not carry: TradingView (Phase 1) and Finviz ownership / short interest (Phase 2).
# Ownership stays in insiderOwnPct / institutionalOwnPct: India's promoter and FII holdings are other measures.
ENRICHED_FIELDS = (
    ('short_float_percent', 'shortFloatPct'),
    ('short_ratio', 'shortRatio'),
    ('insider_own_percent', 'insiderOwnPct'),
    ('institutional_own_percent', 'institutionalOwnPct'),
    ('insider_trans_percent', 'insiderTransPct'),
    ('institutional_trans_percent', 'institutionalTransPct'),
    ('ps_ratio', 'psRatio'),
    ('gross_margin_percent', 'grossMarginPct'),
    ('net_margin_percent', 'netMarginPct'),
    ('roe_percent', 'roePct'),
    ('roic_percent', 'roicPct'),
    ('quick_ratio', 'quickRatio'),
    ('lt_debt_to_equity', 'ltDebtToEquity'),
    ('beta', 'beta'),
    ('volatility_week_percent', 'volatilityWeekPct'),
    ('volatility_month_percent', 'volatilityMonthPct'),
    ('float_shares', 'floatShares'),
    ('shares_outstanding', 'sharesOutstanding'),
    ('eps_forecast_next_quarter', 'epsForecastNextQuarter'),
)


def enrich_row(row, stock, session):
    """Complete one engine row with the US release's own values."""
    # The row engine states traded value in ₹ crore; restate it in millions of dollars.
    dollar_volume = stock.get('dollar_volume')
    row['rupeeVolumeCrore'] = dollar_volume / UNITED_STATES.provider_amount_unit if dollar_volume is not None else None
    listing_age(row, stock, session)
    for src, dst in ENRICHED_FIELDS:
        val = stock.get(src)
        if val is not None:
            row[dst] = val
    if stock.get('news_feed'):
        row['newsFeed'] = stock['news_feed']
    if stock.get('insider_activity'):
        row['insiderActivity'] = stock['insider_activity']
    return row


def refuse_older_session(previous, session):
    """As India's complete_release: never put an older session over the live US release."""
    if previous and str(previous.get('sessionDate') or '') > session:
        raise RuntimeError(f'Refusing to publish US session {session} over the current {previous["sessionDate"]} release')


def _valid_bar_history(data, session_day, label):
    if not isinstance(data, dict) or data.get('version') != 1:
        raise RuntimeError(f'{label} has invalid version')
    days = data.get('days')
    stocks = data.get('stocks')
    if not isinstance(days, list) or not days or not all(isinstance(d, int) and not isinstance(d, bool) for d in days):
        raise RuntimeError(f'{label} has invalid days')
    if days[-1] != session_day:
        raise RuntimeError(f'{label} session {days[-1]} does not match {session_day}')
    if not isinstance(stocks, dict) or not stocks:
        raise RuntimeError(f'{label} has no stocks')
    for sym, entry in stocks.items():
        if not isinstance(sym, str) or not sym or not isinstance(entry, dict):
            raise RuntimeError(f'{label} has invalid stock entry')
        lengths = {len(entry.get(k)) if isinstance(entry.get(k), list) else -1 for k in ('c', 'o', 'h', 'l', 'v')}
        length = next(iter(lengths))
        if len(lengths) != 1 or length <= 0 or length > len(days):
            raise RuntimeError(f'{label} has malformed bar arrays for {sym}')
        for k in ('c', 'o', 'h', 'l', 'v'):
            if not all(type(val) is int for val in entry[k]):  # Whole price steps and shares; a bool is not one.
                raise RuntimeError(f'{label} has invalid {k} value for {sym}')
        if min(entry['v']) < 0:
            raise RuntimeError(f'{label} has out-of-range v value for {sym}')
        # Without `d` the bars are the latest sessions in a row; with it, each bar's position in `days`, in order.
        at = entry.get('d')
        if 'd' in entry and (not isinstance(at, list) or len(at) != length or not all(type(p) is int for p in at)
                             or at != sorted(set(at)) or at[0] < 0 or at[-1] >= len(days)):
            raise RuntimeError(f'{label} has invalid session positions for {sym}')
    return data


def _held_days(days, entry):
    """The sessions an entry's bars belong to, as the app places them."""
    return [days[at] for at in entry['d']] if 'd' in entry else days[-len(entry['c']):]


def verify_release_files(generation, manifest):
    """Ensure every revision-scoped file named in `manifest` exists, is non-empty, and matches the live-data contract."""
    prefix = f"/data/revisions/{manifest['revision']}/"
    missing = []
    for key, value in manifest.items():
        if not key.endswith('Url') or not isinstance(value, str) or not value.startswith(prefix):
            continue
        rel = value[len(prefix):]
        path = generation / rel
        if not path.is_file() or path.stat().st_size == 0:
            missing.append(rel)
    if missing:
        raise RuntimeError(f"Release {manifest['revision'][:12]} missing advertised artifacts: {', '.join(missing)}")
    if 'dhanIdsUrl' in manifest:
        ids = json.loads((generation / 'dhan-ids.json').read_text())
        if not isinstance(ids, dict) or not ids or not all(
            isinstance(k, str) and k and isinstance(v, int) and not isinstance(v, bool) and v > 0
            for k, v in ids.items()
        ):
            raise RuntimeError('dhan-ids.json is empty or invalid')
    session_day = int(manifest['sessionDate'].replace('-', ''))
    full_bars = None
    if 'barHistoryUrl' in manifest:
        full_bars = _valid_bar_history(json.loads(gzip.decompress((generation / 'bar-history.json.gz').read_bytes())), session_day, 'bar-history.json.gz')
    if 'recentBarHistoryUrl' in manifest:
        recent_bars = _valid_bar_history(json.loads(gzip.decompress((generation / 'bar-history-recent.json.gz').read_bytes())), session_day, 'bar-history-recent.json.gz')
        if manifest.get('recentBarHistoryFrom') != recent_bars['days'][0]:
            raise RuntimeError('recentBarHistoryFrom does not match bar-history-recent.json.gz')
        if full_bars is not None:
            if set(recent_bars['stocks']) != set(full_bars['stocks']):
                raise RuntimeError('bar-history-recent.json.gz stocks do not match bar-history.json.gz')
            if recent_bars['days'] != full_bars['days'][-len(recent_bars['days']):]:
                raise RuntimeError('bar-history-recent.json.gz days do not match bar-history.json.gz')
            for sym, recent_entry in recent_bars['stocks'].items():
                full_entry = full_bars['stocks'][sym]
                n = len(recent_entry['c'])
                offset = len(full_entry['c']) - n
                if _held_days(recent_bars['days'], recent_entry) != _held_days(full_bars['days'], full_entry)[max(offset, 0):]:
                    raise RuntimeError(f'bar-history-recent.json.gz sessions do not match bar-history.json.gz for {sym}')
                if n > len(full_entry['c']) or sum(full_entry['c'][:offset + 1]) != recent_entry['c'][0] or recent_entry['c'][1:] != full_entry['c'][offset + 1:]:
                    raise RuntimeError(f'bar-history-recent.json.gz c does not match bar-history.json.gz for {sym}')
                for k in ('o', 'h', 'l', 'v'):
                    if len(recent_entry[k]) != n or recent_entry[k] != full_entry[k][offset:]:
                        raise RuntimeError(f'bar-history-recent.json.gz {k} does not match bar-history.json.gz for {sym}')


def manifest_for(revision, session, total, *, market_overview=False, etf_snapshot=False, financial_history=False,
                 earnings_calendar=False, benchmark=False, dhan_ids=False, bars=False, recent_from=None):
    base = f'/data/revisions/{revision}'
    return {'revision': revision, 'sessionDate': session, 'publishedAt': f'{session}T00:00:00Z', 'schemaVersion': 4,
            **({'earningsCalendarUrl': f'{base}/earnings-calendar.json.gz'} if earnings_calendar else {}),
            **({'benchmarkUrl': f'{base}/benchmark.json.gz'} if benchmark else {}),
            **({'dhanIdsUrl': f'{base}/dhan-ids.json'} if dhan_ids else {}),
            **({'barHistoryUrl': f'{base}/bar-history.json.gz'} if bars else {}),
            **({'recentBarHistoryUrl': f'{base}/bar-history-recent.json.gz', 'recentBarHistoryFrom': recent_from} if recent_from else {}),
            **({'marketOverviewUrl': f'{base}/market-overview.json.gz'} if market_overview else {}),
            **({'etfDatasetUrl': f'{base}/etfs.json.gz'} if etf_snapshot else {}),
            **({'financialHistoryUrl': f'{base}/financial-history.json.gz',
                'financialHistoryUrlTemplate': f'{base}/financial-history/{{symbol}}.json.gz'} if financial_history else {}),
            'market': UNITED_STATES.id, 'currency': UNITED_STATES.currency, 'amountUnit': UNITED_STATES.provider_amount_unit,
            'totalStocks': total, 'datasetUrl': f'{base}/stocks.json', 'datasetGzipUrl': f'{base}/stocks.json.gz',
            'datasetPackedGzipUrl': f'{base}/stocks.packed.json.gz', 'iposUrl': f'{base}/ipos.json.gz'}


def build_us_ipos(stocks, session):
    """Reconstruct US listings and 180-day lockup expiry calendar for recent IPOs (<= 730 days)."""
    ipo_records = []
    sess_date = date.fromisoformat(session)
    for stock in stocks:
        listed = stock.get('listing_date')
        if not listed:
            continue
        try:
            list_date = date.fromisoformat(listed[:10])
            age_days = (sess_date - list_date).days
            if 0 <= age_days <= 730:
                lockup_date = list_date + timedelta(days=180)
                is_passed = sess_date >= lockup_date
                # The US root states amounts in full dollars; the IPO catalogue reads millions ($M) under India's
                # field names, and turnover as rupee_volume / 1e7 (adapter), so rupee_volume carries $M x 1e7.
                mcap = stock.get('market_cap')
                mcap_crore = mcap / UNITED_STATES.provider_amount_unit if mcap is not None else None
                dvol = stock.get('dollar_volume')
                turnover_m = dvol / UNITED_STATES.provider_amount_unit if dvol is not None else None
                ipo_records.append({
                    'symbol': stock['symbol'],
                    'name': stock.get('name') or stock['symbol'],
                    'currency': 'USD',
                    'market': 'us',
                    'listing_date': list_date.isoformat(),
                    'listing_age_calendar_days': age_days,
                    'close': stock.get('close'),
                    'market_cap_crore': mcap_crore,
                    'sector': stock.get('sector'),
                    'industry': stock.get('industry'),
                    'rupee_volume': (turnover_m * 10_000_000) if turnover_m is not None else None,
                    'turnover_crore': turnover_m,
                    'anchor_lock_in_end': lockup_date.isoformat(),
                    'anchor_lock_in_calendar': [{
                        'listing_date': list_date.isoformat(),
                        'unlock_date': lockup_date.isoformat(),
                        'tranche': 100,
                    }],
                    'next_anchor_lock_in_date': None if is_passed else lockup_date.isoformat(),
                })
        except (ValueError, TypeError):
            continue
    ipo_records.sort(key=lambda r: r['listing_date'], reverse=True)
    return {'schema_version': 1, 'as_of_date': session, 'records': ipo_records}


def load_financial_history(root, source_bytes, session):
    """Each stock's statement history in India's FinancialHistory shape (oldest first): quarters from the quarterly
    ledger, and the annual income, balance-sheet and cash-flow series from statement_history.json (the build's)."""
    histories = {}
    extra_source = source_bytes.get('statement_history.json.gz')
    if extra_source is None and (root / 'statement_history.json.gz').is_file():
        extra_source = (root / 'statement_history.json.gz').read_bytes()
    try:
        extra = json.loads(gzip.decompress(extra_source)).get('stocks', {}) if extra_source else {}
    except (OSError, ValueError) as error:
        print(f'WARNING: US annual, balance-sheet and cash-flow history unavailable for {session}: {error}', flush=True)
        extra = {}
    quarterly_source = source_bytes.get('quarterly_financial_history.json.gz') or source_bytes.get('quarterly_financial_history.json')
    if not quarterly_source:
        local_q = root / 'quarterly_financial_history.json.gz'
        if not local_q.is_file():
            local_q = root / 'quarterly_financial_history.json'
        if local_q.is_file():
            quarterly_source = local_q.read_bytes()
    if quarterly_source:
        try:
            q_payload = json.loads(gzip.decompress(quarterly_source) if quarterly_source[:2] == b'\x1f\x8b' else quarterly_source)
            raw_records = q_payload.get('records', [])
            by_sym = {}
            for rec in raw_records:
                by_sym.setdefault(rec['symbol'], []).append(rec)
            for sym, recs in by_sym.items():
                periods = []
                for r in sorted(recs, key=lambda x: x.get('quarter_end') or x.get('period_end') or ''):
                    period_end = r.get('period_end') or r.get('quarter_end')
                    if not period_end:
                        continue
                    periods.append({
                        'period_end': period_end,
                        'filing_date': r.get('filing_date'),
                        'filing_date_basis': r.get('filing_date_basis'),  # reported, or estimated (+45 days; +90 for a fiscal year's last quarter)
                        'revenue': r.get('revenue'),
                        'sales': r.get('sales') or r.get('revenue'),
                        'operating_profit': r.get('operating_profit'),
                        'net_profit': r.get('net_profit'),
                        'profit_before_tax': r.get('profit_before_tax'),
                        'eps': r.get('eps'),
                        'opm': r.get('opm'),
                        'ebitda': r.get('ebitda'),
                    })
                if periods:
                    histories[sym] = {
                        'report_type': 'CONSOLIDATED',
                        'amount_unit': 'USD_MILLION',
                        'observed_on': session,
                        'quarterly': periods,
                        'annual': [],
                    }
        except Exception as error:
            print(f'WARNING: US financial statement history unavailable for {session}: {error}', flush=True)
    for sym, series in extra.items():
        # A stock with yearly or balance-sheet history but no quarters still gets its history.
        histories.setdefault(sym, {'report_type': 'CONSOLIDATED', 'amount_unit': 'USD_MILLION', 'observed_on': session,
                                   'quarterly': [], 'annual': []}).update(series)
    return histories


def write_financial_history(generation, symbols, histories):
    """Every stock's statement history, as India's: a stock without one gets a null file, not a 404."""
    (generation / 'financial-history.json.gz').write_bytes(
        gzip.compress(json.dumps(histories, separators=(',', ':'), allow_nan=False).encode(), mtime=0))
    history_dir = generation / 'financial-history'
    history_dir.mkdir(parents=True, exist_ok=True)
    for sym in symbols:
        if sym and '/' not in sym and '..' not in sym:
            (history_dir / f'{sym}.json.gz').write_bytes(
                gzip.compress(json.dumps(histories.get(sym), separators=(',', ':'), allow_nan=False).encode(), mtime=0))


def archive_us_session(output, manifest, store=None):
    """India's archive_daily_snapshot and register_session in the US layout: the release's packed rows at
    snapshots/us/<date>.json.gz, listed in us/sessions.json. A date already listed keeps its archived revision
    (a same-session retry, or a backfilled date). Returns the new entry, or None."""
    session, revision = manifest['sessionDate'], manifest['revision']
    history = output / US_SESSIONS
    if history.is_file() and any(s['date'] == session for s in json.loads(history.read_text())['sessions']):
        return None
    source = output / 'revisions' / revision / 'stocks.packed.json.gz'
    compressed = source.read_bytes()
    key = f'snapshots/us/{session}.json.gz'
    if store:
        store.run('copyto', str(source), store.remote(key), '--immutable', '--checksum',
                  '--metadata', '--metadata-set', 'content-type=application/gzip')
        if store.cache_command('cat', store.remote(key)) != compressed:
            raise RuntimeError(f'US daily snapshot read-back mismatch: {key}')
    else:
        target = output / key
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            if target.read_bytes() != compressed:
                raise RuntimeError(f'Conflicting US daily snapshot: {key}')
        else:
            # Atomic, so an interrupted write never leaves a truncated archive that a retry reads as a conflict.
            temporary = target.with_name(target.name + '.tmp')
            temporary.write_bytes(compressed)
            temporary.replace(target)
    if not history.is_file():
        # The backfill's shape (tools/generate_historical_snapshots_us.py), which register_session keeps.
        history.parent.mkdir(parents=True, exist_ok=True)
        history.write_text(json.dumps({'version': 1, 'market': UNITED_STATES.id, 'currency': UNITED_STATES.currency,
                                       'sessions': []}, indent=2) + '\n')
    entry = {'date': session, 'revision': revision, 'label': session, 'isHistorical': True, 'market': UNITED_STATES.id}
    register_session(history, entry)
    return entry


def prune_bar_histories(store, live):
    """Deletes the live scans' two bar files (14 MB a release) from every release older than BAR_HISTORY_DAYS but the live one.

    Only the latest release's are ever read; the rest of an old release stays, as past sessions read it. Goes by the
    files' age, not the session list: a second release of one session is not listed, and what a failed run leaves is
    found by the next. Never fails a release, which is live by now.
    """
    try:
        # The first filter that matches decides. The live release can be old itself: an unchanged one published again.
        # Only 64-hex-char release revision directories at depth 2; never match non-revision folders or financial-history/.
        rev_glob = '{{[0-9a-f]{64}}}'
        store.cache_command('delete', store.remote('releases'), '--filter', f'- /{live}/**',
                            '--filter', f'+ /{rev_glob}/bar-history.json.gz',
                            '--filter', f'+ /{rev_glob}/bar-history-recent.json.gz', '--filter', '- *',
                            '--max-depth', '2', '--min-age', f'{BAR_HISTORY_DAYS}d', '--use-server-modtime')
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        print(f'WARNING: old US bar history not deleted: {error}', flush=True)


def publish_us(root, output=OUTPUT, *, workers=0):
    charts_enabled()  # refuses an EDL_CHART_STORAGE other than local or r2, as India's publish does
    root, output = Path(root), Path(output)
    cache = ScannerCache(); cache.refresh(root)
    context, session = us_context(root)
    source_bytes = {path.name: path.read_bytes() for path in sorted(root.glob('*.json.gz'))
                    if path.name != rotation_history.LEDGER_NAME}
    histories = load_financial_history(root, source_bytes, session)
    context['next_results'] = next_results(source_bytes.get('earnings_calendar.json.gz'), session)
    # The Earnings Pulse US archive the workflow copied into the root (tools/us_state.py pulse).
    context['pulse_dates'] = pulse_dates(load_pulse(root, latest=2), session)
    merge_results_dates(context['stocks'], context['pulse_dates'])
    for sym, hist in histories.items():
        if sym in context['stocks']:
            context['stocks'][sym]['financial_statement_history'] = hist
    presets = {p['id']: bridge.translate(p['id'], US_ELIGIBILITY) for p in list_presets()}
    default = bridge.group('AND', bridge.translate('mom_rvol', {'minRvol': 1.5, 'maxRvol': 20}),
                           bridge.translate('trend_price_vs_ma', {'maType': 'SMA', 'maPeriod': 50, 'operator': 'above', 'thresholdPct': 0}))
    tasks = ((stock, cache.frame(root, stock['symbol'], session), [])
             for stock in context['stocks'].values() if stock.get('default_screener_eligible', True))
    rows, default_count = [], 0
    prepared = stock_rows(tasks, context, session, presets, default, workers)
    try:
        for row, default_match in prepared:
            enrich_row(row, context['stocks'][row['symbol']], session)
            rows.append(row); default_count += default_match
    finally:
        prepared.close()
    add_chart_patterns(rows, lambda symbol: cache.frame(root, symbol, session))

    published = public(rows)
    # Charts and rotation are built before the revision, which covers them as India's does: an immutable revision
    # always names the same chart objects and rotation history.
    try:
        chart_root, chart_release = chart_objects(root, session)
    except (RuntimeError, ValueError, KeyError, OSError) as error:
        print(f'WARNING: US charts unavailable for {session}: {error}', flush=True)
        chart_root = chart_release = None
    thematic_path = root / 'us_thematic_universe.json'
    if not thematic_path.is_file():
        thematic_path = Path(__file__).parents[1] / 'DO NOT DELETE EDL PIPELINE' / 'us_thematic_universe.json'
    taxonomy = public(build_us_taxonomy(published, session, thematic_path if thematic_path.is_file() else None))
    rotation, rotation_hash = output / 'rotation', None
    try:
        rotation_hash = rotation_objects(root, cache, published, source_bytes, session, rotation, taxonomy=taxonomy)
    except (ValueError, KeyError, TypeError, OSError) as error:
        print(f'WARNING: US rotation history unavailable for {session}: {error}', flush=True)
    # The ETF scan may be plain etf_snapshot.json, outside the *.json.gz sources above; it is an input of the
    # revision all the same, so a same-session retry with other ETF data gets a new revision.
    etf_source = source_bytes.get('etf_snapshot.json.gz')
    if not etf_source:
        local_etf = root / 'etf_snapshot.json'
        if local_etf.is_file():
            etf_source = local_etf.read_bytes()
    # SPY's closes in India's benchmark.json shape (the market benchmark the app compares against), named by benchmarkUrl.
    benchmark = benchmark_series(root, source_bytes, session, UNITED_STATES.benchmark, 'S&P 500 (SPY)')
    # Recent daily bars of every stock, for the app's live scans.
    aligned = [row['symbol'] for row in published if row.get('historyAligned')]
    frame_of = lambda symbol: cache.frame(root, symbol, session)
    bars = bar_history(aligned, frame_of, session)
    recent_bars = bar_history(aligned, frame_of, session, RECENT_SESSIONS)
    if bars is None:
        print(f'::warning::No US stock has usable daily bars for {session}; published without live scan history.', flush=True)
    digest = hashlib.sha256(b'market:us')
    digest.update(bars or b'no-bars')
    for name, data in source_bytes.items():
        digest.update(name.encode()); digest.update(data)
    digest.update(b'etf_snapshot'); digest.update(etf_source or b'no-etfs')
    # As are the published financial histories (their source can be plain JSON too).
    digest.update(json.dumps(histories, sort_keys=True, separators=(',', ':')).encode())
    here = Path(__file__).parent
    for name in CODE_FILES:
        digest.update(name.encode()); digest.update((here / name).read_bytes())
    digest.update(json.dumps(rows, sort_keys=True, separators=(',', ':')).encode())
    digest.update((taxonomy['version'] if taxonomy else 'no-taxonomy').encode())
    digest.update((rotation_hash or 'no-rotation').encode())
    digest.update((chart_release or 'no-charts').encode())
    digest.update(json.dumps(benchmark, separators=(',', ':')).encode())
    revision = digest.hexdigest()

    rows = published
    payload = {'revision': revision, 'asOfDate': session, 'market': UNITED_STATES.id, 'currency': UNITED_STATES.currency,
               'amountUnit': UNITED_STATES.provider_amount_unit, 'totalStocks': len(rows), 'stocks': rows,
               'technicalMetricsVersion': 1, 'extendedMetricsVersion': 1, 'presetRuleMatchesVersion': 1,
               'referenceCounts': {'rvol15Sma50': default_count}}
    generation = output / 'revisions' / revision
    stock_bytes = write_json(generation / 'stocks.json', payload)
    (generation / 'stocks.json.gz').write_bytes(gzip.compress(stock_bytes, compresslevel=6, mtime=0))
    packed = json.dumps(pack_snapshot(payload), separators=(',', ':'), allow_nan=False).encode()
    (generation / 'stocks.packed.json.gz').write_bytes(gzip.compress(packed, compresslevel=9, mtime=0))
    # US listings & Lockup Expiration Desk
    ipo_payload = build_us_ipos(context['stocks'].values(), session)
    (generation / 'ipos.json.gz').write_bytes(
        gzip.compress(json.dumps(ipo_payload, separators=(',', ':'), allow_nan=False).encode(), mtime=0))

    # ETF snapshot for US market (its source was read, and fingerprinted, before the revision)
    etf_bytes = None
    if etf_source:
        try:
            raw = json.loads(gzip.decompress(etf_source) if etf_source[:2] == b'\x1f\x8b' else etf_source)
            etfs = public(build_etf_snapshot(raw, session, revision, market='us'))
            etf_bytes = json.dumps(pack_snapshot(etfs), separators=(',', ':'), allow_nan=False).encode()
        except (ValueError, KeyError, TypeError, OSError) as error:
            print(f'::warning::US ETF snapshot unavailable for {session}: {error}. Run "US ETF Snapshot Only" to add the ETFs.', flush=True)
    if etf_bytes is not None:
        (generation / 'etfs.json.gz').write_bytes(gzip.compress(etf_bytes, mtime=0))

    # Multi-quarter financial statement history
    if histories:
        write_financial_history(generation, context['stocks'], histories)

    # The Market page: breadth, sector and industry breadth, and the benchmark ETFs as index cards.
    overview = market_overview(source_bytes, session, KEY_INDICES)
    if overview is not None:
        (generation / 'market-overview.json.gz').write_bytes(gzip.compress(
            json.dumps(overview, separators=(',', ':'), allow_nan=False).encode(), compresslevel=9, mtime=0))
    # The upcoming results, as India's earnings-calendar.json (edl_pipeline.markets.us.earnings builds it).
    calendar_bytes = source_bytes.get('earnings_calendar.json.gz')
    if calendar_bytes is not None:
        calendar = public(json.loads(gzip.decompress(calendar_bytes)))
        (generation / 'earnings-calendar.json.gz').write_bytes(gzip.compress(
            json.dumps(calendar, separators=(',', ':'), allow_nan=False).encode(), compresslevel=9, mtime=0))
    if benchmark is not None:
        (generation / 'benchmark.json.gz').write_bytes(gzip.compress(
            json.dumps(benchmark, separators=(',', ':'), allow_nan=False).encode(), compresslevel=9, mtime=0))
    # Symbol -> Dhan id, for the app's live US prices (dhan.live_ids).
    dhan_ids = source_bytes.get('dhan_ids.json.gz')
    if dhan_ids is not None:
        (generation / 'dhan-ids.json').write_bytes(gzip.decompress(dhan_ids))
    if bars is not None:
        (generation / 'bar-history.json.gz').write_bytes(bars)
        (generation / 'bar-history-recent.json.gz').write_bytes(recent_bars)
    manifest = manifest_for(revision, session, len(rows), market_overview=overview is not None,
                            etf_snapshot=etf_bytes is not None, financial_history=bool(histories),
                            earnings_calendar=calendar_bytes is not None, benchmark=benchmark is not None,
                            dhan_ids=dhan_ids is not None, bars=bars is not None,
                            recent_from=next(iter(json.loads(gzip.decompress(recent_bars))['days']), None) if recent_bars is not None else None)
    if taxonomy:
        taxonomy_bytes = json.dumps(taxonomy, separators=(',', ':'), allow_nan=False).encode()
        (generation / 'theme-classification.json.gz').write_bytes(gzip.compress(taxonomy_bytes, mtime=0))
        manifest['themeClassificationUrl'] = f'/data/revisions/{revision}/theme-classification.json.gz'
        manifest['themeClassificationVersion'] = taxonomy['version']
    # The Charts page's symbol search and list (India's chart directory, the same fields).
    directory = {'revision': revision, 'asOfDate': session,
                 'stocks': [{key: row[key] for key in CHART_DIRECTORY_FIELDS if key in row} for row in rows]}
    (generation / 'chart-directory.json.gz').write_bytes(gzip.compress(
        json.dumps(directory, separators=(',', ':'), allow_nan=False).encode(), compresslevel=9, mtime=0))
    manifest['chartDirectoryUrl'] = f'/data/revisions/{revision}/chart-directory.json.gz'
    if chart_release:
        chart_index = json.loads((chart_root / 'index.json').read_text())
        write_json(generation / 'data-index.json', chart_index)
        # Served next to the pointer when published locally; R2 replaces these with the bucket's addresses below.
        manifest.update(schemaVersion=7, chartRevision=chart_release,
                        dataIndexUrl=f'/data/revisions/{revision}/data-index.json', objectUrlTemplate='/data/objects/{hash}.json.gz')
        if not enabled():  # an R2 release uploads them from chart_root and never reads a local copy
            local_objects = output / 'objects'
            local_objects.mkdir(parents=True, exist_ok=True)
            for file in (chart_root / 'objects').glob('*.json.gz'):
                # As India's: an existing object must hold its own hash; a new one is copied whole, then renamed.
                target = local_objects / file.name
                if target.exists():
                    if file_digest(target) != file.stem.removesuffix('.json'):
                        raise RuntimeError(f'Local immutable object content mismatch: {target}')
                else:
                    temporary = target.with_name(target.name + '.tmp')
                    shutil.copyfile(file, temporary)
                    temporary.replace(target)
    if rotation_hash:
        manifest['rotationHistoryObject'] = rotation_hash
        # Served next to the pointer when published locally; R2 replaces it with the bucket's address below.
        manifest['rotationUrlTemplate'] = '/data/rotation/{hash}.json.gz'
    previous_path = output / POINTER
    refuse_older_session(json.loads(previous_path.read_text()) if previous_path.is_file() else None, session)
    # Before anything is uploaded: a release that fails this leaves nothing behind in R2.
    verify_release_files(generation, manifest)
    write_json(generation / 'release.json', manifest)
    store = None
    if enabled():
        store = R2Store(inventory=US_INVENTORY)
        present = stored_pointers(store)
        # The live pointer is in R2, not in this checkout: check it before anything is uploaded.
        if POINTER in present:
            refuse_older_session(json.loads(store.cache_command('cat', store.remote(f'{POINTER_PREFIX}/{POINTER}'))), session)
        # The US refresh runs no site_data pull: extend the live session list, which the backfill also extends.
        if US_SESSIONS in present:
            (output / US_SESSIONS).parent.mkdir(parents=True, exist_ok=True)
            store.cache_command('copyto', store.remote(f'{POINTER_PREFIX}/{US_SESSIONS}'), str(output / US_SESSIONS))
    # Archived once the revision is in place (in R2 after its upload, below): a failed upload must not leave an
    # immutable snapshot that a corrected same-session release could not replace.
    session_record = None if store else archive_us_session(output, manifest)
    write_json(output / POINTER, manifest)
    if enabled():
        if chart_release:
            # Objects first (each verified), then the index that names them, as India's releases do.
            files = store.upload_objects(chart_root / 'objects', store.load_inventory(None))
            manifest['dataIndexUrl'] = f'{store.base_url}/releases/{revision}/index.json'
            manifest['objectUrlTemplate'] = f'{store.base_url}/objects/{{hash}}.json.gz'
            store.write_release(chart_index, f'releases/{revision}/index.json')
            try:
                store.write_inventory(files)
            except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired, RuntimeError) as error:
                print(f'WARNING: US object verification record not saved: {error}', flush=True)
        if manifest.get('rotationHistoryObject'):
            # As India's: a rotation upload failure drops the Rotation page, not the whole release.
            try:
                store.upload_rotation(rotation)
                manifest['rotationUrlTemplate'] = f'{store.base_url}/{ROTATION_PREFIX}/{{hash}}.json.gz'
            except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired, RuntimeError) as error:
                print(f'WARNING: US rotation upload unavailable; publishing without rotation: {error}', flush=True)
                manifest.pop('rotationHistoryObject', None)
                manifest.pop('rotationUrlTemplate', None)
        # The final manifest as the revision's release.json (the app reads it for an earlier revision), then the
        # revision's files, and the pointer last.
        write_json(generation / 'release.json', manifest)
        write_json(output / POINTER, manifest)
        upload_revision(store, generation, f'releases/{revision}')
        session_record = archive_us_session(output, manifest, store)
        # As India's: the session list before the pointer.
        if session_record:
            upload_pointer(store, output, US_SESSIONS)
        upload_pointer(store, output, POINTER)
        prune_bar_histories(store, revision)
    elif os.environ.get('EDL_CHART_STORAGE', 'local') == 'r2':
        raise RuntimeError('R2 configuration missing (' + ', '.join(missing_r2_settings()) + '); the US release is local only.')
    if rotation_hash:
        # The advanced membership ledger is carried to the next run only once its release is published (as India's).
        ledger_path = root / rotation_history.LEDGER_NAME
        try:
            ledger_path.with_name(ledger_path.name + '.tmp').replace(ledger_path)
        except OSError as error:
            print(f'WARNING: US rotation ledger was not saved: {error}', flush=True)
    prune_etf_snapshots(output, revision)
    print(f'Published US scanner revision {revision[:12]}: {len(rows)} stocks, {len(presets)} presets', flush=True)
    return manifest


if __name__ == '__main__':
    publish_us(Path(os.environ['EDL_US_BASE_DIR']), workers=min(2, max(0, (os.cpu_count() or 1) - 1)))
