import io
import json
import subprocess
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import numpy as np
import pandas as pd

from chart_patterns import DETECTOR, add_chart_patterns


def frame(*steps):
    """Daily bars whose closes run straight between the given (sessions, close) steps, each bar 1% tall."""
    close = np.concatenate([np.linspace(start, end, sessions, endpoint=False)
                            for (_, start), (sessions, end) in zip(steps, steps[1:])] + [[steps[-1][1]]])
    return pd.DataFrame({'Open': close, 'High': close * 1.005, 'Low': close * .995, 'Close': close})


# A 30% climb in two weeks, then a small drift: a bull flag.
FLAG = frame((0, 98), (240, 100), (10, 130), (8, 125))
FALLING = frame((0, 130), (258, 98))


def node_reads_typescript():
    try:
        return subprocess.run(['node', str(DETECTOR)], capture_output=True, timeout=30).returncode == 0
    except OSError:
        return False


class ChartPatternTests(unittest.TestCase):
    @unittest.skipUnless(node_reads_typescript(), 'needs Node 22.18 or later')
    def test_rows_carry_the_patterns_the_app_would_find(self):
        broken = FLAG.copy()
        broken.loc[250, 'Low'] = float('nan')
        frames = {'FLAG': FLAG, 'FALLING': FALLING, 'BROKEN': broken}
        rows = [{'symbol': symbol, 'historyAligned': True} for symbol in frames] + [{'symbol': 'STALE', 'historyAligned': False}]
        add_chart_patterns(rows, frames.get)
        self.assertEqual([row.get('patterns') for row in rows], [['BULL_FLAG'], [], [], None])

    @unittest.skipUnless(node_reads_typescript(), 'needs Node 22.18 or later')
    def test_a_blue_sky_breakout_clears_the_whole_history(self):
        breakout = frame((0, 100), (250, 130), (30, 118), (14, 131.5))
        older = pd.concat([frame((0, 150), (40, 101)), breakout], ignore_index=True)
        cleared = pd.concat([frame((0, 130.7), (40, 101)), breakout], ignore_index=True)
        frames = {'RECORD': breakout, 'CLEARED': cleared, 'OLDER_BARS': older, 'OLDER_RECORD': breakout, 'UNKNOWN': breakout}
        highs = {'RECORD': 132.2, 'CLEARED': 132.2, 'OLDER_BARS': 132.2, 'OLDER_RECORD': 180, 'UNKNOWN': None}
        rows = [{'symbol': symbol, 'historyAligned': True, 'allTimeHigh': highs[symbol]} for symbol in frames]
        add_chart_patterns(rows, frames.get)
        self.assertEqual(['BLUE_SKY' in row['patterns'] for row in rows], [True, True, False, False, False])

    def test_a_failure_leaves_the_rows_without_patterns_and_warns(self):
        failures = (FileNotFoundError('node'), subprocess.TimeoutExpired('node', 120))
        answers = (subprocess.CompletedProcess([], 1, '', 'SyntaxError'), subprocess.CompletedProcess([], 0, json.dumps([]), ''))
        for outcome in (*failures, *answers):
            rows, output = [{'symbol': 'FLAG', 'historyAligned': True}], io.StringIO()
            with patch('chart_patterns.subprocess.run', side_effect=[outcome]), redirect_stdout(output):
                add_chart_patterns(rows, {'FLAG': FLAG}.get)
            self.assertNotIn('patterns', rows[0])
            self.assertIn('::warning::Chart patterns unavailable', output.getvalue())


if __name__ == '__main__':
    unittest.main()
