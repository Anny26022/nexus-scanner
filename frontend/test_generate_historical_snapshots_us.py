import gzip
import json
from pathlib import Path
import sys
import tempfile
import unittest
from datetime import date

import numpy as np
import pandas as pd

# Frontend CI discovers tests from frontend/, where the sibling tools/ folder is not importable.
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import generate_historical_snapshots_us as gen  # noqa: E402
from edl_pipeline.scanner.indicators import indicator_series  # noqa: E402


def frame_of(closes, highs=None, lows=None, opens=None, volumes=None):
    n = len(closes)
    return pd.DataFrame({
        "Open": closes - 0.5 if opens is None else opens,
        "High": closes + 1.0 if highs is None else highs,
        "Low": closes - 1.0 if lows is None else lows,
        "Close": closes,
        "Volume": np.full(n, 1_000_000.0) if volumes is None else volumes,
    })


def nyse_sessions(start, count):
    days = [day for day in pd.bdate_range(start, periods=count * 2) if gen.calendar.is_nyse_session_day(day.date())]
    return pd.DatetimeIndex(days[:count])


def write_history(directory, symbol, dates, closes):
    frame = frame_of(np.asarray(closes, dtype=float))
    frame.insert(0, "Date", [day.strftime("%Y-%m-%d") for day in dates])
    frame.to_csv(Path(directory) / f"{symbol}.csv", index=False)


class AnyRules(dict):
    """Empty engine values for any stock and session, for tests of the rest of the row."""
    def __missing__(self, key):
        return AnyRules({'metrics': {}, 'presetRuleMatches': {}, 'presetMatches': {}})


NO_RULES = AnyRules()


class GenerateHistoricalSnapshotsUsTests(unittest.TestCase):
    def test_calculate_technicals_us_computes_core_metrics(self):
        # 260 synthetic sessions with rising price and volume
        closes = np.linspace(50.0, 160.0, 260)
        frame = frame_of(closes)
        tech = gen.calculate_technicals_us(frame.Open.values, closes, frame.High.values, frame.Low.values, frame.Volume.values)

        self.assertEqual(tech['close'], 160.0)
        self.assertEqual(tech['high'], 161.0)
        self.assertEqual(tech['low'], 159.0)
        self.assertAlmostEqual(tech['sma10'], float(np.mean(closes[-10:])), places=1)
        self.assertAlmostEqual(tech['sma20'], float(np.mean(closes[-20:])), places=1)
        self.assertAlmostEqual(tech['sma50'], float(np.mean(closes[-50:])), places=1)
        self.assertAlmostEqual(tech['sma200'], float(np.mean(closes[-200:])), places=1)
        self.assertTrue(tech['close_above_sma20'])
        self.assertTrue(tech['close_above_sma50'])
        self.assertTrue(tech['sma50_above_sma200'])
        self.assertEqual(tech['rvol'], 1.0)
        self.assertGreater(tech['rsi14'], 70.0)  # Consistently rising price has high RSI
        self.assertAlmostEqual(tech['dist52wHighPct'], -0.62, places=2)

    def test_rsi_and_atr_match_the_live_wilder_series(self):
        rng = np.random.default_rng(7)
        closes = np.clip(np.cumsum(rng.normal(0, 2, 400)) + 100.0, 5.0, None)
        frame = frame_of(closes, highs=closes + rng.uniform(0.5, 3, 400), lows=closes - rng.uniform(0.5, 3, 400))
        tech = gen.calculate_technicals_us(frame.Open.values, closes, frame.High.values, frame.Low.values, frame.Volume.values)
        self.assertAlmostEqual(tech['rsi14'], round(float(indicator_series(frame, 'RSI', 14).iloc[-1]), 2))
        # The live ATR (advanced_metrics_processor): Wilder smoothing over the whole history, not the last 56 bars.
        true_range = pd.concat([frame.High - frame.Low, (frame.High - frame.Close.shift(1)).abs(),
                                (frame.Low - frame.Close.shift(1)).abs()], axis=1).max(axis=1)
        live_atr = true_range.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean().iloc[-1]
        self.assertAlmostEqual(tech['atr14'], round(float(live_atr), 6))

    def test_short_history_leaves_windowed_values_unavailable(self):
        closes = np.linspace(10.0, 12.0, 30)
        frame = frame_of(closes)
        tech = gen.calculate_technicals_us(frame.Open.values, closes, frame.High.values, frame.Low.values, frame.Volume.values)
        self.assertIsNotNone(tech['sma20'])
        for key in ('sma50', 'sma200', 'ema50', 'ema200', 'dist52wHighPct', 'dist52wLowPct', 'return63',
                    'daily_turnover_50_m', 'return5yPct', 'close_above_sma50', 'sma50_above_sma200'):
            self.assertIsNone(tech[key], key)
        presets = gen.preset_matches(tech, None)
        self.assertFalse(presets['trend_template'])
        self.assertFalse(presets['lib-52w-high-breakout'])
        self.assertFalse(presets['vcp_contraction'])

    def test_session_frame_keeps_only_nyse_sessions(self):
        raw = pd.DataFrame({
            'Date': ['2024-01-02', '2024-01-01', '2024-01-06', '2024-01-03', '2024-01-03'],
            'Open': [1, 1, 1, 1, 2], 'High': [1, 1, 1, 1, 2], 'Low': [1, 1, 1, 1, 2],
            'Close': [1, 1, 1, 1, 2], 'Volume': [1, 1, 1, 1, 2],
        })
        frame = gen.session_frame(raw)
        self.assertEqual([d.isoformat() for d in frame['Date'].dt.date], ['2024-01-02', '2024-01-03'])
        self.assertEqual(frame['Close'].iloc[-1], 2)

    def test_rs_ratings_rank_returns_relative_to_spy(self):
        dates = pd.bdate_range('2023-01-02', periods=300)
        spy = pd.DataFrame({'Date': dates, 'Close': np.linspace(100.0, 130.0, 300)})
        histories = {
            'FAST': pd.DataFrame({'Date': dates, 'Close': np.linspace(100.0, 200.0, 300)}),
            'SLOW': pd.DataFrame({'Date': dates, 'Close': np.linspace(100.0, 110.0, 300)}),
            'SHORT': pd.DataFrame({'Date': dates[-100:], 'Close': np.linspace(100.0, 300.0, 100)}),
        }
        aligned = {symbol: gen.align_with_spy(history, spy) for symbol, history in histories.items()}
        ratings = gen.rs_ratings_vs_spy(aligned, dates[-1].date())
        self.assertEqual(ratings, {'FAST': 99, 'SLOW': 1})
        # No SPY bar on the session: no ratings rather than ratings against a stale benchmark.
        stale = {symbol: gen.align_with_spy(history, spy.iloc[:-1]) for symbol, history in histories.items()}
        self.assertEqual(gen.rs_ratings_vs_spy(stale, dates[-1].date()), {})

    def test_precomputed_join_matches_live_relative_strength_on_every_session(self):
        from build_rs_ratings import relative_strength_scores
        dates = pd.bdate_range('2023-01-02', periods=320)
        rng = np.random.default_rng(7)
        spy = pd.DataFrame({'Date': dates, 'Close': 100 * np.cumprod(1 + rng.normal(0, 0.01, 320))})
        # A stock with a missing day, so the join and the session positions differ.
        stock = pd.DataFrame({'Date': dates, 'Close': 50 * np.cumprod(1 + rng.normal(0, 0.02, 320))}).drop(index=290)
        aligned = gen.align_with_spy(stock, spy)
        for day in dates[250:]:
            session = day.date()
            expected = relative_strength_scores(stock[stock['Date'] <= day], spy[spy['Date'] <= day], session)
            if session not in set(stock['Date'].dt.date):
                expected = None
            actual = gen.relative_scores_at(aligned, session)
            if expected is None:
                self.assertIsNone(actual, session)
            else:
                self.assertEqual(set(actual), set(expected))
                for key in expected:
                    self.assertAlmostEqual(actual[key], expected[key], places=12)

    def test_window_load_keeps_only_window_sessions_with_full_history_values(self):
        dates = nyse_sessions('2022-01-03', 420)
        rng = np.random.default_rng(11)
        spy = pd.DataFrame({'Date': dates, 'Close': 100 * np.cumprod(1 + rng.normal(0, 0.01, 420))})
        window = [day.date() for day in dates[-10:]]
        with tempfile.TemporaryDirectory() as tmpdir:
            for symbol in ('AAA', 'BBB'):
                write_history(tmpdir, symbol, dates, 50 * np.cumprod(1 + rng.normal(0, 0.02, 420)))
            stocks = gen.load_stock_sessions(Path(tmpdir), ['AAA', 'BBB'], spy, window)
            for symbol in ('AAA', 'BBB'):
                # The unsliced computation the backfill used to keep in memory for every stock.
                full = gen.session_frame(pd.read_csv(Path(tmpdir) / f'{symbol}.csv'))
                technicals, aligned = gen.technical_frame(full), gen.align_with_spy(full, spy)
                positions = {day: i for i, day in enumerate(full['Date'].dt.date)}
                loaded = stocks[symbol]
                self.assertEqual(len(loaded['technicals']), len(window))
                for day in window:
                    self.assertEqual(gen.row_technicals(loaded['technicals'].iloc[loaded['rows'][day]]),
                                     gen.row_technicals(technicals.iloc[positions[day]]))
                    self.assertEqual(loaded['relative'][day], gen.relative_scores_at(aligned, day))
                self.assertEqual(gen.row_technicals(loaded['technicals'].iloc[-1])['historySessions'], 420)

    def test_session_writes_rs_rating_field_india_writes(self):
        dates = nyse_sessions('2022-01-03', 300)
        spy = pd.DataFrame({'Date': dates, 'Close': np.linspace(100.0, 130.0, 300)})
        with tempfile.TemporaryDirectory() as tmpdir:
            write_history(tmpdir, 'FAST', dates, np.linspace(100.0, 200.0, 300))
            write_history(tmpdir, 'SLOW', dates, np.linspace(100.0, 110.0, 300))
            stocks = gen.load_stock_sessions(Path(tmpdir), ['FAST', 'SLOW'], spy, [dates[-1].date()])
        payload = gen.build_session_payload(dates[-1].date(), stocks, {}, '2026-11-21', {}, NO_RULES)
        ratings = {row['symbol']: row['rsRating'] for row in payload['stocks']}
        self.assertEqual(ratings, {'FAST': 99, 'SLOW': 1})
        self.assertFalse(any('rsRsi' in row for row in payload['stocks']))

    def test_universe_is_todays_screenable_list_once_per_symbol(self):
        rows = [{'Sym': 'AAPL', 'DispSym': 'Apple Inc'}, {'Sym': 'aapl ', 'DispSym': 'Apple Inc'},
                {'Sym': 'XYZ.P', 'DispSym': 'XYZ Corp - Preferred Stock'}, {'Sym': 'MSFT', 'DispSym': 'Microsoft'}]
        symbols = gen.screenable_symbols(rows)
        self.assertEqual(symbols, ['AAPL', 'MSFT'])
        dates = nyse_sessions('2024-01-02', 30)
        spy = pd.DataFrame({'Date': dates, 'Close': np.linspace(100.0, 110.0, 30)})
        with tempfile.TemporaryDirectory() as tmpdir:
            for symbol in ('AAPL', 'MSFT', 'OLDCO'):  # OLDCO: an orphan CSV of a renamed or delisted company
                write_history(tmpdir, symbol, dates, np.linspace(10.0, 20.0, 30))
            stocks = gen.load_stock_sessions(Path(tmpdir), symbols + ['AAPL'], spy, [dates[-1].date()])
        payload = gen.build_session_payload(dates[-1].date(), stocks, {}, '2026-11-21', {}, NO_RULES)
        self.assertEqual(sorted(row['symbol'] for row in payload['stocks']), ['AAPL', 'MSFT'])
        self.assertEqual(payload['totalStocks'], 2)
        self.assertIn('survivorshipBias', payload['pointInTimeCoverage'])
        self.assertIn('as of 2026-11-21', payload['pointInTimeCoverage']['metadata'])

    def test_earnings_age_counts_nyse_sessions(self):
        # Friday 2024-11-22 filing: Monday is 1 session later; Thanksgiving 2024-11-28 is not a session.
        self.assertEqual(gen.earnings_age(['2024-11-22'], date(2024, 11, 25)), ('2024-11-22', 1))
        self.assertEqual(gen.earnings_age(['2024-11-22'], date(2024, 11, 29)), ('2024-11-22', 4))
        self.assertEqual(gen.earnings_age(['2024-11-22'], date(2024, 11, 22)), ('2024-11-22', 0))
        self.assertEqual(gen.earnings_age(['2024-12-05'], date(2024, 11, 29)), (None, None))

    def test_registered_session_dates(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            manifest_path = Path(tmpdir) / 'us' / 'sessions.json'
            manifest_path.parent.mkdir(parents=True)
            self.assertEqual(gen.registered_session_dates(manifest_path), set())

            manifest_path.write_text(json.dumps({
                'version': 1,
                'market': 'us',
                'sessions': [
                    {'date': '2024-01-02', 'revision': 'rev1'},
                    {'date': '2024-01-03', 'revision': 'rev2'},
                ]
            }))
            dates = gen.registered_session_dates(manifest_path)
            self.assertEqual(dates, {'2024-01-02', '2024-01-03'})

    def test_malformed_manifest_raises_instead_of_reading_as_empty(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            manifest_path = Path(tmpdir) / 'sessions.json'
            manifest_path.write_text('{"sessions": [')
            with self.assertRaises(ValueError):
                gen.registered_session_dates(manifest_path)
            manifest_path.write_text('{"version": 1}')
            with self.assertRaises(ValueError):
                gen.registered_session_dates(manifest_path)

    def test_write_atomically_replaces_whole_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / '2024-01-02.json.gz'
            gen.write_atomically(target, gzip.compress(b'{"a":1}'))
            self.assertEqual(json.loads(gzip.decompress(target.read_bytes())), {'a': 1})
            self.assertEqual([p.name for p in Path(tmpdir).iterdir()], [target.name])

    def test_metadata_from_dhan_list_then_finviz(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / 'us_ownership_universe.json').write_text(json.dumps({
                'AAPL': {'finviz_sector': 'Technology', 'finviz_industry': 'Consumer Electronics'},
                'XYZ': {'finviz_sector': 'Financial', 'finviz_industry': 'Banks - Regional'},
            }))
            rows = [{'Sym': 'AAPL', 'DispSym': 'Apple Inc', 'Sector': 'Information Technology', 'SubSector': 'Hardware'}]
            meta = gen.load_stock_metadata(root, fetch_universe=lambda kind: rows)
            self.assertEqual(meta['AAPL'], {'name': 'Apple Inc', 'sector': 'Information Technology', 'industry': 'Hardware'})
            self.assertEqual(meta['XYZ'], {'name': None, 'sector': 'Financial', 'industry': 'Banks - Regional'})

    def test_only_reported_earnings_dates_are_used(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / 'quarterly_financial_history.json.gz').write_bytes(gzip.compress(json.dumps({'records': [
                {'symbol': 'AAPL', 'filing_date': '2024-02-14', 'filing_date_basis': 'estimated', 'sales': 1},
                {'symbol': 'AAPL', 'filing_date': '2024-05-02', 'filing_date_basis': 'reported', 'sales': 2},
            ]}).encode()))
            self.assertEqual(gen.load_reported_earnings(root), {'AAPL': ['2024-05-02']})

    def test_filter_values_come_from_the_live_engine_without_a_market_cap_floor(self):
        dates = nyse_sessions('2023-01-03', 300)
        session = dates[-11].date()  # later bars exist and must not be read
        spy = pd.DataFrame({'Date': dates, 'Close': np.linspace(100.0, 110.0, 300)})
        closes = {'UP': np.linspace(50.0, 100.0, 300), 'PENNY': np.linspace(0.101, 0.143, 300)}
        with tempfile.TemporaryDirectory() as tmpdir:
            for symbol, values in closes.items():
                frame = frame_of(values, highs=values * 1.01, lows=values * 0.99, opens=values)
                frame.insert(0, 'Date', dates)
                frame.to_csv(Path(tmpdir) / f'{symbol}.csv', index=False)
            stocks = gen.load_stock_sessions(Path(tmpdir), list(closes), spy, [session])
            rules = gen.load_stock_rules(Path(tmpdir), stocks, spy, [session], {})
        payload = gen.build_session_payload(session, stocks, {}, '2026-11-21', {}, rules)
        json.dumps(payload, allow_nan=False)
        rows = {row['symbol']: row for row in payload['stocks']}
        up = rows['UP']
        history = pd.Series(closes['UP'][:-10])
        self.assertAlmostEqual(up['metrics']['ema21'], history.ewm(span=21, adjust=False).mean().iloc[-1])
        self.assertEqual(up['metrics']['CONSECUTIVE_UP_DAYS'], 289)
        self.assertGreater(up['metrics']['RELATIVE_STRENGTH'], 0)
        self.assertEqual(up['ema20'], up['metrics']['ema20'])
        # A scan is answered without the unknown market cap; one that needs it stays unanswered.
        self.assertIs(up['presetMatches']['lib-stage-two'], True)
        self.assertIsNone(up['presetRuleMatches']['lib-garp'])
        self.assertIs(rows['PENNY']['presetMatches']['lib-stage-two'], False)  # below the $5 floor
        self.assertGreater(rows['PENNY']['close'], rows['PENNY']['metrics']['ema20'])  # not rounded to cents
        self.assertAlmostEqual(up['distAthPct'], 0.99)  # positive below the high, as live
        self.assertEqual(up['sector'], 'Unclassified')

    def test_a_zero_price_in_the_history_leaves_only_its_values_unavailable(self):
        dates = nyse_sessions('2023-01-03', 300)
        session = dates[-1].date()
        spy = pd.DataFrame({'Date': dates, 'Close': np.linspace(100.0, 110.0, 300)})
        for sessions_back, field in ((5, 'return5'), (1, 'gapPct')):
            closes = np.linspace(1.0, 2.0, 300)
            closes[-1 - sessions_back] = 0.0
            with tempfile.TemporaryDirectory() as tmpdir:
                write_history(tmpdir, 'ZERO', dates, closes)
                stocks = gen.load_stock_sessions(Path(tmpdir), ['ZERO'], spy, [session])
                rules = gen.load_stock_rules(Path(tmpdir), stocks, spy, [session], {})
            payload = gen.build_session_payload(session, stocks, {}, '2026-11-21', {}, rules)
            json.dumps(payload, allow_nan=False)
            metrics = payload['stocks'][0]['metrics']
            self.assertIsNone(metrics[field])
            self.assertIsNotNone(metrics['return21'])

    def test_row_leaves_non_point_in_time_fields_unavailable(self):
        closes = np.linspace(50.0, 160.0, 260)
        frame = frame_of(closes)
        tech = gen.calculate_technicals_us(frame.Open.values, closes, frame.High.values, frame.Low.values, frame.Volume.values)
        row = gen.build_stock_row('AAPL', tech, {'name': 'Apple Inc'}, '2024-01-02', None, None, NO_RULES['AAPL'][None])
        for key in ('quarterlySales', 'quarterlyEps', 'marketCapCrore', 'shortFloatPct', 'institutionalOwnPct'):
            self.assertIsNone(row[key], key)
        self.assertEqual(row['asOfDate'], '2024-01-02')
        self.assertEqual(row['metadataAsOfDate'], '2024-01-02')  # or Sector and Industry filters find nothing


if __name__ == '__main__':
    unittest.main()
