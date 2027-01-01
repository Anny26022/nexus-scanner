import gzip
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
import unittest
from unittest import mock

import pandas as pd

from bar_history import bar_history
import publish_us
from publish_snapshot import tradingview_row
import site_data


class PublishUsTests(unittest.TestCase):

    def test_sub_industry_is_a_sub_theme_of_the_primary_theme(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'us_thematic_universe.json').write_text(json.dumps({'ACME': {
                'primary_theme': 'Robotics', 'themes': ['Space', 'Robotics'],
                'subthemes': ['Space - Launch', 'Robotics - Industrial', 'Robotics - Surgical']}}))
            (root / 'us_theme_catalog.json').write_text(json.dumps({'themes': [
                {'value': 'space', 'label': 'Space', 'subthemes': [{'value': 'l', 'label': 'Space - Launch'}]},
                {'value': 'robotics', 'label': 'Robotics', 'subthemes': [
                    {'value': 'i', 'label': 'Robotics - Industrial'}, {'value': 's', 'label': 'Robotics - Surgical'}]}]}))
            record = publish_us.build_us_taxonomy([{'symbol': 'ACME', 'industry': 'Machinery'}], '2026-11-12',
                                                  root / 'us_thematic_universe.json')['records']['ACME']
        self.assertEqual(record['theme'], 'Robotics')
        self.assertEqual(record['subIndustry'], 'Robotics - Industrial')

    def test_older_session_guard_tolerates_a_pointer_without_a_session(self):
        publish_us.refuse_older_session({'sessionDate': None}, '2026-11-12')
        with self.assertRaises(RuntimeError):
            publish_us.refuse_older_session({'sessionDate': '2026-11-13'}, '2026-11-12')
    def test_the_release_has_its_own_pointer_and_declares_its_units(self):
        self.assertEqual(publish_us.POINTER, 'us/current.json')
        self.assertIn(publish_us.POINTER, site_data.POINTERS)
        manifest = publish_us.manifest_for('a' * 64, '2026-11-09', 3)
        self.assertEqual((manifest['market'], manifest['currency'], manifest['amountUnit']), ('us', 'USD', 1_000_000))
        self.assertNotIn('marketOverviewUrl', manifest)
        self.assertNotIn('etfDatasetUrl', manifest)
        self.assertNotIn('financialHistoryUrl', manifest)
        self.assertNotIn('dhanIdsUrl', manifest)
        base = '/data/revisions/' + 'a' * 64
        self.assertEqual(publish_us.manifest_for('a' * 64, '2026-11-09', 3, market_overview=True)['marketOverviewUrl'],
                         base + '/market-overview.json.gz')
        self.assertEqual(publish_us.manifest_for('a' * 64, '2026-11-09', 3, etf_snapshot=True)['etfDatasetUrl'],
                         base + '/etfs.json.gz')
        self.assertEqual(publish_us.manifest_for('a' * 64, '2026-11-09', 3, dhan_ids=True)['dhanIdsUrl'], base + '/dhan-ids.json')
        fin_manifest = publish_us.manifest_for('a' * 64, '2026-11-09', 3, financial_history=True)
        self.assertEqual(fin_manifest['financialHistoryUrl'], base + '/financial-history.json.gz')
        self.assertEqual(fin_manifest['financialHistoryUrlTemplate'], base + '/financial-history/{symbol}.json.gz')
        self.assertEqual({key: manifest[key] for key in ('datasetUrl', 'datasetGzipUrl', 'datasetPackedGzipUrl', 'iposUrl')},
                         {'datasetUrl': base + '/stocks.json', 'datasetGzipUrl': base + '/stocks.json.gz',
                          'datasetPackedGzipUrl': base + '/stocks.packed.json.gz', 'iposUrl': base + '/ipos.json.gz'})

    def test_a_release_publishes_the_live_price_ids_and_names_them(self):
        ids = {'AAPL': 10000025, 'BRK.B': 10001427}

        def release(folder, with_ids):
            root, output = Path(folder) / 'root', Path(folder) / 'output'
            root.mkdir()
            if with_ids:
                (root / 'dhan_ids.json.gz').write_bytes(gzip.compress(json.dumps(ids).encode()))
            # No stocks, charts or rotation: only the release's own files are under test.
            with mock.patch.multiple(publish_us, ScannerCache=mock.DEFAULT, enabled=lambda: False, charts_enabled=lambda: False,
                                     us_context=lambda root: ({'stocks': {}}, '2026-11-09'), stock_rows=lambda *args: (row for row in ()),
                                     benchmark_series=lambda *args: None, market_overview=lambda *args: None,
                                     chart_objects=mock.Mock(side_effect=ValueError('no charts')),
                                     rotation_objects=mock.Mock(side_effect=ValueError('no rotation'))), \
                    mock.patch.dict('os.environ', {'EDL_CHART_STORAGE': 'local'}):
                publish_us.publish_us(root, output)
            pointer = json.loads((output / publish_us.POINTER).read_text())
            return pointer, output / 'revisions' / pointer['revision']

        with tempfile.TemporaryDirectory() as tmp:
            pointer, generation = release(tmp, with_ids=True)
            self.assertEqual(pointer['dhanIdsUrl'], f"/data/revisions/{pointer['revision']}/dhan-ids.json")
            self.assertEqual(json.loads((generation / 'dhan-ids.json').read_text()), ids)
        with tempfile.TemporaryDirectory() as tmp:
            pointer, generation = release(tmp, with_ids=False)
            self.assertNotIn('dhanIdsUrl', pointer)
            self.assertFalse((generation / 'dhan-ids.json').exists())

    def test_a_release_publishes_the_bar_files_and_names_them(self):
        bars = frame(pd.bdate_range(end='2026-11-09', periods=12), [10.0] * 12)

        def release(folder, aligned, bars=bars, **patches):
            root, output = Path(folder) / 'root', Path(folder) / 'output'
            root.mkdir()
            row = {'symbol': 'AAPL', 'historyAligned': aligned}
            with mock.patch.multiple(publish_us, ScannerCache=mock.Mock(return_value=mock.Mock(frame=lambda *args: bars)),
                                     enabled=lambda: False, charts_enabled=lambda: False,
                                     us_context=lambda root: ({'stocks': {'AAPL': {'symbol': 'AAPL'}}}, '2026-11-09'),
                                     stock_rows=lambda *args: (item for item in [(row, False)]),
                                     enrich_row=lambda *args: None, add_chart_patterns=lambda *args: None,
                                     benchmark_series=lambda *args: None, market_overview=lambda *args: None,
                                     chart_objects=mock.Mock(side_effect=ValueError('no charts')),
                                     rotation_objects=mock.Mock(side_effect=ValueError('no rotation'))), \
                    mock.patch.multiple(publish_us, **{'R2Store': publish_us.R2Store, **patches}), \
                    mock.patch.dict('os.environ', {'EDL_CHART_STORAGE': 'local'}):
                publish_us.publish_us(root, output)
            pointer = json.loads((output / publish_us.POINTER).read_text())
            return pointer, output / 'revisions' / pointer['revision']

        with tempfile.TemporaryDirectory() as tmp:
            pointer, generation = release(tmp, aligned=True)
            for key, name, sessions in (('barHistoryUrl', 'bar-history.json.gz', 12), ('recentBarHistoryUrl', 'bar-history-recent.json.gz', 10)):
                self.assertEqual(pointer[key], f"/data/revisions/{pointer['revision']}/{name}")
                held = json.loads(gzip.decompress((generation / name).read_bytes()))
                self.assertEqual((len(held['days']), list(held['stocks'])), (sessions, ['AAPL']))
            self.assertEqual(pointer['recentBarHistoryFrom'], held['days'][0])
        with tempfile.TemporaryDirectory() as tmp:
            pointer, generation = release(tmp, aligned=False)
            self.assertFalse({'barHistoryUrl', 'recentBarHistoryUrl', 'recentBarHistoryFrom'} & set(pointer))
            self.assertFalse(list(generation.glob('bar-history*')))
        # Aligned, but over the price limit: the release still goes out, without the two files.
        with tempfile.TemporaryDirectory() as tmp:
            pointer, generation = release(tmp, aligned=True, bars=frame(pd.bdate_range(end='2026-11-09', periods=12), [300_000.0] * 12))
            self.assertFalse({'barHistoryUrl', 'recentBarHistoryUrl', 'recentBarHistoryFrom'} & set(pointer))
            self.assertFalse(list(generation.glob('bar-history*')))
        # In R2 mode a release that fails its check has touched nothing in R2.
        store = mock.Mock()
        with tempfile.TemporaryDirectory() as tmp, self.assertRaisesRegex(RuntimeError, 'bad release'):
            release(tmp, aligned=True, enabled=lambda: True, R2Store=store,
                    verify_release_files=mock.Mock(side_effect=RuntimeError('bad release')))
        store.assert_not_called()

    def test_a_failed_cleanup_of_old_bar_files_does_not_stop_the_release(self):
        store = mock.Mock(cache_command=mock.Mock(side_effect=subprocess.CalledProcessError(1, ['rclone'])))
        with mock.patch('builtins.print') as printed:
            publish_us.prune_bar_histories(store, 'live')
        self.assertEqual(printed.call_count, 1)

    @unittest.skipUnless(shutil.which('rclone'), 'rclone is not installed')
    def test_real_rclone_deletes_only_the_bar_files_of_old_releases(self):
        bars = ('bar-history.json.gz', 'bar-history-recent.json.gz')
        kept = ('release.json', 'stocks.json.gz', 'bar-history-audit.json.gz', 'financial-history.json.gz', 'financial-history/bar-history.json.gz')
        with tempfile.TemporaryDirectory() as tmp:
            bucket = Path(tmp)
            live, previous, old, older = 'a' * 64, 'b' * 64, 'c' * 64, 'd' * 64
            for release, days in ((live, 30), (previous, 4), (old, 6), (older, 60), ('archive-manual', 60)):
                for name in (*kept, *bars):
                    path = bucket / 'releases' / release / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text('x')
                    os.utime(path, (time.time() - days * 86_400,) * 2)
            other = bucket / 'objects' / old / bars[0]
            other.parent.mkdir(parents=True)
            other.write_text('x')
            os.utime(other, (0, 0))

            class Store:
                remote = staticmethod(lambda key: str(bucket / key))

                def cache_command(self, *args):
                    return subprocess.run([shutil.which('rclone'), *args], check=True, capture_output=True, timeout=60).stdout
            publish_us.prune_bar_histories(Store(), live)
            names = lambda release: {path.relative_to(bucket / 'releases' / release).as_posix() for path in (bucket / 'releases' / release).rglob('*.*') if path.is_file()}
            for release in (old, older):
                self.assertEqual(names(release), set(kept))
            for release in (live, previous, 'archive-manual'):
                self.assertEqual(names(release), {*kept, *bars})
            self.assertTrue(other.is_file())

    def test_us_floors_cover_every_preset_eligibility_rule(self):
        rules = json.loads((Path(__file__).parent / 'src/data/presetEligibility.json').read_text())
        self.assertEqual(set(publish_us.US_ELIGIBILITY), {rule['id'] for rule in rules})
        # $300M market cap, a $5 close and $2M a day of turnover, not India's ₹ floors.
        self.assertEqual(publish_us.US_ELIGIBILITY, {'minMarketCapCr': 300, 'minPrice': 5, 'minTurnoverCr': 2})

    def test_us_rows_carry_the_us_scan_and_only_its_dollar_values(self):
        snapshot = {'source': publish_us.TRADINGVIEW_US, 'as_of_date': '2026-11-09', 'currency': 'USD', 'financial_currency': 'USD',
                    'market': {'performance_1m_pct': 4.2}, 'financials': {}, 'technicals': {}}
        stock = {'tradingview_snapshot': snapshot}
        us = (publish_us.TRADINGVIEW_US, 'USD')
        self.assertEqual(tradingview_row(stock, '2026-11-09', us)['values']['market.performance_1m_pct'], 4.2)
        # India's release never takes the US scan, and the US release refuses other currencies.
        self.assertIsNone(tradingview_row(stock, '2026-11-09'))
        rupees = {'tradingview_snapshot': {**snapshot, 'currency': 'INR'}}
        self.assertIsNone(tradingview_row(rupees, '2026-11-09', us)['values']['market.performance_1m_pct'])

    def test_listing_age_counts_nyse_sessions_when_the_history_is_shorter(self):
        row = {'metrics': {'LISTING_AGE_DAYS': None}, 'historyAligned': True}
        publish_us.listing_age(row, {'listing_date': '1980-12-12'}, '2026-11-09')
        self.assertGreater(row['metrics']['LISTING_AGE_DAYS'], 11_000)
        # Over a holiday (Thanksgiving 2024-11-28), sessions exclude the holiday: 4 sessions, not 5 weekdays.
        holiday_row = {'metrics': {'LISTING_AGE_DAYS': None}, 'historyAligned': True}
        publish_us.listing_age(holiday_row, {'listing_date': '2024-11-25'}, '2024-12-02')
        self.assertEqual(holiday_row['metrics']['LISTING_AGE_DAYS'], 4)
        # The engine's own count (a listing inside the stored history) stands.
        recent = {'metrics': {'LISTING_AGE_DAYS': 791}, 'historyAligned': True}
        publish_us.listing_age(recent, {'listing_date': '2023-09-14'}, '2026-11-09')
        self.assertEqual(recent['metrics']['LISTING_AGE_DAYS'], 791)
        unknown = {'metrics': {'LISTING_AGE_DAYS': None}, 'historyAligned': True}
        publish_us.listing_age(unknown, {}, '2026-11-09')
        self.assertIsNone(unknown['metrics']['LISTING_AGE_DAYS'])

    def test_us_rotation_uses_its_benchmarks_universes_and_floors(self):
        import rotation_history as rh
        from test_rotation_history import sessions
        days = sessions(340)
        flat = [(day, 100.) for day in days]
        rows = [{'symbol': f'S{i}', 'sector': 'Technology', 'industry': 'Software', 'marketCapCrore': 500,
                 'metrics': {'turnover30': 5}, 'indexMemberships': ['S&P 500', 'RUSSELL 1000']} for i in range(4)]
        rows.append({'symbol': 'TINY', 'sector': 'Technology', 'industry': 'Software', 'marketCapCrore': 50,
                     'metrics': {'turnover30': 0.5}, 'indexMemberships': []})
        index, shards, _ = rh.build(days[-1], rows, {row['symbol']: flat for row in rows},
                                    {code: flat for code in publish_us.ROTATION_BENCHMARKS}, {}, market=publish_us.US_ROTATION)
        self.assertEqual(set(index['benchmarks']), {'SPX', 'NDX', 'DJI', 'RUT', 'EW'})
        self.assertEqual(index['universes'], dict(publish_us.US_ROTATION.universes))
        self.assertEqual({group['l'] for group in index['groups']}, {'sector', 'industry'})
        # A $50M company trading $0.5M a day is below the US floors for a group composite.
        self.assertEqual(next(group for group in index['groups'] if group['id'] == 'sector:Technology')['m'], ['S0', 'S1', 'S2', 'S3'])
        self.assertEqual(next(stock for stock in index['stocks'] if stock['s'] == 'S0')['h'], 'core')

    def test_us_rotation_with_finviz_thematic_taxonomy(self):
        import rotation_history as rh
        from test_rotation_history import sessions
        days = sessions(340)
        flat = [(day, 100.) for day in days]
        symbols = ['NVDA', 'AMD', 'MSFT', 'AAPL', 'KO']
        rows = [{'symbol': sym, 'sector': 'Technology', 'industry': 'Semiconductors', 'marketCapCrore': 3000000,
                 'metrics': {'turnover30': 500}, 'indexMemberships': ['S&P 500', 'RUSSELL 1000']}
                for sym in symbols]

        # A fixture, not the committed crawl: Finviz can reclassify a stock, and the weekly sync must still commit.
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder)
        thematic_path = folder / 'us_thematic_universe.json'
        thematic_path.write_text(json.dumps({sym: {'primary_theme': 'Artificial Intelligence', 'themes': ['Artificial Intelligence'],
                                                   'subthemes': ['AI - Compute & Acceleration']} for sym in symbols[:3]}))
        (folder / 'us_theme_catalog.json').write_text(json.dumps({'themes': [{
            'value': 'ai', 'label': 'Artificial Intelligence',
            'subthemes': [{'value': 'aicompute', 'label': 'AI - Compute & Acceleration'}]}]}))
        taxonomy = publish_us.build_us_taxonomy(rows, days[-1], thematic_path)
        self.assertEqual(taxonomy['schemaVersion'], 1)
        self.assertIn('NVDA', taxonomy['records'])
        self.assertEqual(taxonomy['records']['NVDA']['theme'], 'Artificial Intelligence')
        # A stock with no thematic record keeps its sector and industry, and no theme (a theme group needs three).
        self.assertFalse(taxonomy['records'].get('KO', {}).get('theme'))

        index, shards, _ = rh.build(days[-1], rows, {row['symbol']: flat for row in rows},
                                    {code: flat for code in publish_us.ROTATION_BENCHMARKS},
                                    taxonomy['records'], market=publish_us.US_ROTATION)
        self.assertEqual(index['market'], 'us')  # copied watchlist lines use bare US tickers
        group_levels = {group['l'] for group in index['groups']}
        self.assertIn('theme', group_levels)
        ai_group = next(group for group in index['groups'] if group['id'] == 'theme:Artificial Intelligence')
        self.assertIn('NVDA', ai_group['m'])
        self.assertNotIn('KO', ai_group['m'])

    def test_us_rows_enrich_phase_1_and_phase_2_fields(self):
        stock = {
            'symbol': 'AAPL',
            'dollar_volume': 50_000_000,
            'short_float_percent': 1.45,
            'short_ratio': 1.82,
            'insider_own_percent': 0.08,
            'institutional_own_percent': 61.2,
            'insider_trans_percent': -2.1,
            'institutional_trans_percent': 0.45,
            # Present in the source, never published: no analyst ratings in US data.
            'target_price': 250.0,
            'target_price_upside_percent': 12.5,
            'analyst_rating': 'Buy',
            'ps_ratio': 8.2,
            'gross_margin_percent': 46.2,
            'net_margin_percent': 24.1,
            'roe_percent': 147.2,
            'roic_percent': 58.1,
            'quick_ratio': 0.88,
            'lt_debt_to_equity': 1.4,
            'beta': 1.1,
            'news_feed': [{'title': 'Apple Earnings Beat', 'link': 'https://example.com'}],
            'insider_activity': [{'insider': 'Tim Cook', 'transaction': 'Sale'}],
        }
        stock.update(volatility_week_percent=2.1, volatility_month_percent=2.8, float_shares=15_100_000_000,
                     shares_outstanding=15_200_000_000, eps_forecast_next_quarter=1.6)
        row = publish_us.enrich_row({'symbol': 'AAPL', 'metrics': {}}, stock, '2026-11-09')
        self.assertEqual(row['rupeeVolumeCrore'], 50.0)
        self.assertEqual(row['shortFloatPct'], 1.45)
        self.assertEqual(row['shortRatio'], 1.82)
        self.assertEqual(row['insiderOwnPct'], 0.08)
        self.assertEqual(row['institutionalOwnPct'], 61.2)
        # US ownership is never relabelled as India's promoter or FII holding.
        self.assertNotIn('promoterHoldingPct', row)
        self.assertNotIn('fiiHoldingPct', row)
        self.assertEqual((row['volatilityWeekPct'], row['volatilityMonthPct']), (2.1, 2.8))
        self.assertEqual((row['floatShares'], row['sharesOutstanding']), (15_100_000_000, 15_200_000_000))
        self.assertEqual(row['epsForecastNextQuarter'], 1.6)
        for field in ('targetPrice', 'targetPriceUpsidePct', 'analystRating'):
            self.assertNotIn(field, row)
        self.assertEqual(len(row['newsFeed']), 1)
        self.assertEqual(len(row['insiderActivity']), 1)

    def test_an_older_session_never_replaces_the_live_us_release(self):
        publish_us.refuse_older_session(None, '2026-11-09')
        publish_us.refuse_older_session({'sessionDate': '2026-11-09'}, '2026-11-09')  # a same-session retry
        publish_us.refuse_older_session({'sessionDate': '2026-11-06'}, '2026-11-09')
        with self.assertRaisesRegex(RuntimeError, 'Refusing'):
            publish_us.refuse_older_session({'sessionDate': '2026-11-10'}, '2026-11-09')

    def test_load_financial_history_normalizes_to_standard_schema(self):
        records = [
            {'symbol': 'AAPL', 'quarter_end': '2024-09-30', 'revenue': 94930, 'net_profit': 20540, 'eps': 1.64, 'filing_date': '2024-10-31'},
            {'symbol': 'AAPL', 'quarter_end': '2024-06-30', 'revenue': 85780, 'net_profit': 21450, 'eps': 1.40, 'filing_date': '2024-08-14',
             'filing_date_basis': 'estimated'},
            {'symbol': 'MSFT', 'quarter_end': '2024-09-30', 'revenue': 65590, 'net_profit': 24670, 'eps': 3.30, 'filing_date': '2024-10-30'},
        ]
        import gzip
        payload = {'records': records}
        source_bytes = {'quarterly_financial_history.json.gz': gzip.compress(json.dumps(payload).encode())}
        histories = publish_us.load_financial_history(Path('/dummy'), source_bytes, '2024-11-09')
        self.assertIn('AAPL', histories)
        self.assertIn('MSFT', histories)
        aapl = histories['AAPL']
        self.assertEqual(aapl['report_type'], 'CONSOLIDATED')
        self.assertEqual(aapl['amount_unit'], 'USD_MILLION')
        self.assertEqual(aapl['observed_on'], '2024-11-09')
        self.assertEqual(len(aapl['quarterly']), 2)
        # Standard ascending order (oldest first, latest last)
        self.assertEqual(aapl['quarterly'][0]['period_end'], '2024-06-30')
        self.assertEqual(aapl['quarterly'][1]['period_end'], '2024-09-30')
        self.assertEqual(aapl['quarterly'][1]['revenue'], 94930)
        self.assertEqual(aapl['quarterly'][1]['sales'], 94930)
        self.assertEqual(aapl['quarterly'][0]['filing_date_basis'], 'estimated')

    def test_a_stock_without_statement_history_gets_a_null_file_as_in_india(self):
        import gzip
        with tempfile.TemporaryDirectory() as tmp:
            generation = Path(tmp)
            history = {'quarterly': [{'period_end': '2024-09-30'}], 'annual': []}
            publish_us.write_financial_history(generation, ['AAPL', 'NEWCO', '../X'], {'AAPL': history})
            read = lambda name: json.loads(gzip.decompress((generation / 'financial-history' / name).read_bytes()))
            self.assertEqual(read('AAPL.json.gz'), history)
            self.assertIsNone(read('NEWCO.json.gz'))
            self.assertEqual(sorted(p.name for p in (generation / 'financial-history').iterdir()), ['AAPL.json.gz', 'NEWCO.json.gz'])

    def test_each_session_is_archived_in_the_us_layout_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            for revision, data in (('a' * 64, b'first'), ('b' * 64, b'retry')):
                (output / 'revisions' / revision).mkdir(parents=True)
                (output / 'revisions' / revision / 'stocks.packed.json.gz').write_bytes(data)
            (output / 'sessions.json').write_text('{"version": 1, "sessions": []}')
            entry = publish_us.archive_us_session(output, {'sessionDate': '2026-11-12', 'revision': 'a' * 64})
            self.assertEqual(entry, {'date': '2026-11-12', 'revision': 'a' * 64, 'label': '2026-11-12',
                                     'isHistorical': True, 'market': 'us'})
            self.assertEqual((output / 'snapshots/us/2026-11-12.json.gz').read_bytes(), b'first')
            history = json.loads((output / 'us/sessions.json').read_text())
            self.assertEqual((history['market'], history['currency'], history['sessions']), ('us', 'USD', [entry]))
            # A same-session retry keeps the archived revision; India's list and snapshots are never touched.
            self.assertIsNone(publish_us.archive_us_session(output, {'sessionDate': '2026-11-12', 'revision': 'b' * 64}))
            self.assertEqual((output / 'snapshots/us/2026-11-12.json.gz').read_bytes(), b'first')
            self.assertEqual(json.loads((output / 'us/sessions.json').read_text())['sessions'], [entry])
            self.assertEqual((output / 'sessions.json').read_text(), '{"version": 1, "sessions": []}')
            self.assertEqual(sorted(p.name for p in (output / 'snapshots').iterdir()), ['us'])
            # A later session joins the backfilled ones, newest first.
            publish_us.archive_us_session(output, {'sessionDate': '2026-11-13', 'revision': 'b' * 64})
            self.assertEqual([s['date'] for s in json.loads((output / 'us/sessions.json').read_text())['sessions']],
                             ['2026-11-13', '2026-11-12'])

    def test_the_us_archive_is_uploaded_and_read_back_in_r2(self):
        class Store:
            def __init__(self):
                self.calls = []
            def remote(self, key):
                return 'r2:' + key
            def run(self, *args):
                self.calls.append(args)
            def cache_command(self, *args):
                self.calls.append(('cache',) + args)
                return b'rows'
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            (output / 'revisions' / ('a' * 64)).mkdir(parents=True)
            (output / 'revisions' / ('a' * 64) / 'stocks.packed.json.gz').write_bytes(b'rows')
            store = Store()
            publish_us.archive_us_session(output, {'sessionDate': '2026-11-12', 'revision': 'a' * 64}, store)
            self.assertEqual(store.calls[0][2], 'r2:snapshots/us/2026-11-12.json.gz')
            self.assertIn('--immutable', store.calls[0])
            self.assertEqual(store.calls[1], ('cache', 'cat', 'r2:snapshots/us/2026-11-12.json.gz'))  # read back
            self.assertFalse((output / 'snapshots').exists())
            self.assertEqual(len(json.loads((output / 'us/sessions.json').read_text())['sessions']), 1)

    def test_the_manifest_names_the_earnings_calendar_only_when_published(self):
        with_calendar = publish_us.manifest_for('a' * 64, '2026-11-20', 10, earnings_calendar=True)
        self.assertEqual(with_calendar['earningsCalendarUrl'], f"/data/revisions/{'a' * 64}/earnings-calendar.json.gz")
        self.assertNotIn('earningsCalendarUrl', publish_us.manifest_for('a' * 64, '2026-11-20', 10))

    def test_the_manifest_names_the_spy_benchmark_only_when_published(self):
        with_benchmark = publish_us.manifest_for('a' * 64, '2026-11-20', 10, benchmark=True)
        self.assertEqual(with_benchmark['benchmarkUrl'], f"/data/revisions/{'a' * 64}/benchmark.json.gz")
        self.assertNotIn('benchmarkUrl', publish_us.manifest_for('a' * 64, '2026-11-20', 10))

    def test_verify_release_files_rejects_missing_or_empty_advertised_artifacts(self):
        with tempfile.TemporaryDirectory() as folder:
            generation = Path(folder)
            revision = 'a' * 64
            manifest = publish_us.manifest_for(revision, '2026-11-20', 10, dhan_ids=True, bars=True, recent_from=20261120)
            for name in ('stocks.json', 'stocks.json.gz', 'stocks.packed.json.gz', 'ipos.json.gz'):
                (generation / name).write_bytes(b'ok')
            (generation / 'dhan-ids.json').write_text('{"AAPL":1}')
            bars = gzip.compress(json.dumps({
                'version': 1, 'days': [20261120],
                'stocks': {'AAPL': {'c': [100], 'o': [0], 'h': [0], 'l': [0], 'v': [10]}},
            }).encode())
            (generation / 'bar-history.json.gz').write_bytes(bars)
            (generation / 'bar-history-recent.json.gz').write_bytes(bars)
            publish_us.verify_release_files(generation, manifest)

            bad_from = publish_us.manifest_for(revision, '2026-11-20', 10, dhan_ids=True, bars=True, recent_from=20261110)
            with self.assertRaisesRegex(RuntimeError, 'recentBarHistoryFrom'):
                publish_us.verify_release_files(generation, bad_from)

            for bad_payload in (
                {'version': 1, 'days': [20261120], 'stocks': {'AAPL': {'c': [90, 100], 'o': [0, 0], 'h': [0, 0], 'l': [0, 0], 'v': [10, 10]}}},
                {'version': 1, 'days': [20261120], 'stocks': {'AAPL': {'c': [None], 'o': [0], 'h': [0], 'l': [0], 'v': [10]}}},
                {'version': 1, 'days': [20261120], 'stocks': {'AAPL': {'c': [99], 'o': [0], 'h': [0], 'l': [0], 'v': [10]}}},
            ):
                (generation / 'bar-history-recent.json.gz').write_bytes(gzip.compress(json.dumps(bad_payload).encode()))
                with self.assertRaisesRegex(RuntimeError, 'bar-history-recent.json.gz'):
                    publish_us.verify_release_files(generation, manifest)
            (generation / 'bar-history-recent.json.gz').write_bytes(bars)

            (generation / 'dhan-ids.json').write_text('{"AAPL":null}')
            with self.assertRaisesRegex(RuntimeError, 'dhan-ids.json'):
                publish_us.verify_release_files(generation, manifest)
            (generation / 'dhan-ids.json').write_text('{"AAPL":1}')

            bad_bars = gzip.compress(json.dumps({'version': 1, 'days': [20250101], 'stocks': {'AAPL': {'c': [100]}}}).encode())
            (generation / 'bar-history-recent.json.gz').write_bytes(bad_bars)
            with self.assertRaisesRegex(RuntimeError, 'bar-history-recent.json.gz'):
                publish_us.verify_release_files(generation, manifest)
            (generation / 'bar-history-recent.json.gz').write_bytes(bars)

            advertised = [value.rsplit('/', 1)[1] for key, value in manifest.items() if key.endswith('Url')]
            self.assertEqual(len(advertised), 7)
            for name in advertised:
                held = (generation / name).read_bytes()
                for breaks in ((generation / name).unlink, lambda: (generation / name).write_bytes(b'')):
                    with self.subTest(name=name):
                        breaks()
                        with self.assertRaisesRegex(RuntimeError, f'missing advertised artifacts: {name}$'):
                            publish_us.verify_release_files(generation, manifest)
                        (generation / name).write_bytes(held)
            publish_us.verify_release_files(generation, manifest)

    def test_both_bar_files_must_place_a_stock_on_the_same_sessions(self):
        days = ['2026-11-18', '2026-11-19', '2026-11-20']
        gap = frame([days[0], days[2]], [5, 6])
        frames = {'FULL': frame(days, [10, 11, 12]), 'GAP': gap}
        with tempfile.TemporaryDirectory() as folder:
            generation = Path(folder)
            for name in ('stocks.json', 'stocks.json.gz', 'stocks.packed.json.gz', 'ipos.json.gz'):
                (generation / name).write_bytes(b'ok')
            full, recent = (bar_history(frames, frames.get, days[-1], sessions) for sessions in (300, 2))
            (generation / 'bar-history.json.gz').write_bytes(full)
            (generation / 'bar-history-recent.json.gz').write_bytes(recent)
            manifest = publish_us.manifest_for('a' * 64, days[-1], 2, bars=True, recent_from=20261119)
            publish_us.verify_release_files(generation, manifest)
            # The same prices, one session early: only the position gives it away.
            shifted = json.loads(gzip.decompress(recent)); shifted['stocks']['GAP']['d'] = [0]
            (generation / 'bar-history-recent.json.gz').write_bytes(gzip.compress(json.dumps(shifted).encode()))
            with self.assertRaisesRegex(RuntimeError, 'sessions do not match .* for GAP'):
                publish_us.verify_release_files(generation, manifest)

    def test_bar_history_values_and_session_positions_are_checked(self):
        def check(**entry):
            bars = {'c': [100, 1], 'o': [0, 0], 'h': [0, 0], 'l': [0, 0], 'v': [10, 10]}
            publish_us._valid_bar_history({'version': 1, 'days': [20261118, 20261119, 20261120],
                                           'stocks': {'AAPL': {**bars, **entry}}}, 20261120, 'bars')
        check()            # Shorter than `days` without positions: listed later, the latest sessions.
        check(d=[0, 2])
        for entry in ({'c': [100, 1.5]}, {'c': [100, '1']}, {'c': [100, True]}, {'v': [10, -1]}, {'d': None}, {'d': [2]},
                      {'d': [2, 0]}, {'d': [1, 1]}, {'d': [-1, 2]}, {'d': [0, 3]}, {'d': [0, '2']}):
            with self.subTest(entry=entry), self.assertRaises(RuntimeError):
                check(**entry)

    def test_us_ipo_record_structure_and_lockup_calculation(self):
        from datetime import date, timedelta
        sess_date = date.fromisoformat('2026-11-09')
        # Stock listed 100 days ago (lockup upcoming)
        list_100 = sess_date - timedelta(days=100)
        lockup_100 = list_100 + timedelta(days=180)
        # Stock listed 200 days ago (lockup passed)
        list_200 = sess_date - timedelta(days=200)

        stocks = {
            'IPO1': {'symbol': 'IPO1', 'name': 'Recent IPO 1', 'listing_date': list_100.isoformat(),
                     'close': 45.0, 'market_cap': 2_500_000_000, 'dollar_volume': 15_000_000, 'sector': 'Tech', 'industry': 'Software'},
            'IPO2': {'symbol': 'IPO2', 'name': 'Older IPO 2', 'listing_date': list_200.isoformat(),
                     'close': 12.0, 'market_cap': 350_000_000, 'dollar_volume': 3_000_000, 'sector': 'Health', 'industry': 'Biotech'},
        }

        # Exercise the production builder directly
        ipo_payload = publish_us.build_us_ipos(stocks.values(), sess_date.isoformat())
        self.assertEqual(ipo_payload['schema_version'], 1)
        ipo_records = ipo_payload['records']
        self.assertEqual(len(ipo_records), 2)
        # Recent IPO
        rec1 = ipo_records[0]
        self.assertEqual(rec1['symbol'], 'IPO1')
        self.assertEqual(rec1['listing_age_calendar_days'], 100)
        self.assertEqual(rec1['market_cap_crore'], 2500.0)
        self.assertEqual(rec1['turnover_crore'], 15.0)
        # The keys and units the IPO adapter reads: turnoverCrore = rupee_volume / 1e7, in $M here.
        self.assertEqual(rec1['rupee_volume'] / 10_000_000, 15.0)
        self.assertEqual(rec1['anchor_lock_in_calendar'], [{'listing_date': list_100.isoformat(),
                                                            'unlock_date': lockup_100.isoformat(), 'tranche': 100}])
        self.assertEqual(rec1['next_anchor_lock_in_date'], lockup_100.isoformat())

        # Older IPO (lockup passed)
        rec2 = ipo_records[1]
        self.assertEqual(rec2['symbol'], 'IPO2')
        self.assertEqual(rec2['listing_age_calendar_days'], 200)
        self.assertIsNone(rec2['next_anchor_lock_in_date'])
        # Full dollars are always restated in $M, however small the company.
        tiny = publish_us.build_us_ipos([{'symbol': 'TINY', 'listing_date': list_100.isoformat(), 'market_cap': 800_000,
                                          'dollar_volume': 250_000}], sess_date.isoformat())['records'][0]
        self.assertEqual((tiny['market_cap_crore'], tiny['turnover_crore']), (0.8, 0.25))


def frame(dates, closes):
    return pd.DataFrame({'Date': pd.to_datetime(dates), 'Open': [close - 0.5 for close in closes], 'High': [close + 1 for close in closes],
                         'Low': [close - 1 for close in closes], 'Close': closes, 'Volume': [1000.0 + i for i in range(len(closes))]})


class BarHistoryTests(unittest.TestCase):
    def test_bars_survive_the_round_trip(self):
        days = ['2026-12-28', '2026-12-29', '2026-12-30']
        frames = {
            'FULL': frame(days, [10, 10.1234, 9]),
            'NEW': frame(days[1:], [20, 21]),        # listed later: still every latest session, so no dates
            'GAP': frame([days[0], days[2]], [5, 6]),
            'STOPPED': frame(days[:2], [7, 7]),
            'BRK.A': frame(days, [886_260, 886_261, 886_262]),
            'FELL': frame(days, [300_000, 9, 9]),    # over the limit only before the recent sessions
        }
        data = json.loads(gzip.decompress(bar_history([*frames, 'NONE'], frames.get, '2026-12-30')))
        self.assertEqual(data['days'], [20261228, 20261229, 20261230])
        self.assertEqual(set(data['stocks']), {'FULL', 'NEW', 'GAP'})
        self.assertEqual([symbol for symbol, stock in data['stocks'].items() if 'd' in stock], ['GAP'])
        self.assertEqual(data['stocks']['GAP']['d'], [0, 2])
        self.assertEqual(data['stocks']['FULL'], {'c': [100_000, 1234, -11_234], 'o': [-5000] * 3, 'h': [10_000] * 3, 'l': [5000] * 3, 'v': [1000, 1001, 1002]})
        recent = json.loads(gzip.decompress(bar_history(frames, frames.get, '2026-12-30', 2)))
        self.assertEqual(recent['days'], [20261229, 20261230])
        self.assertEqual(recent['stocks']['FULL']['c'], [101_234, -11_234])
        self.assertEqual(set(recent['stocks']), set(data['stocks']))
        self.assertEqual(recent['stocks']['GAP']['c'], [60_000])
        self.assertNotIn('d', recent['stocks']['GAP'])   # its one bar is the latest session, which needs no dates


if __name__ == '__main__':
    unittest.main()
