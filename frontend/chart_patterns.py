"""Each row's `patterns`: the chart patterns its daily bars are in on the session.

The rules live only in src/patterns/chartPatterns.ts, the file the app runs on live bars and to draw the shapes, so a
published match and the chart can't disagree. Node runs it here (22.18 or later, which reads TypeScript as it is).
"""
import json
import subprocess
from pathlib import Path

DETECTOR = Path(__file__).with_name('src') / 'patterns/chartPatterns.ts'
COLUMNS = ('Open', 'High', 'Low', 'Close')
#: The detector reads no further back.
BARS = 300
SCRIPT = f'''
import {{ text }} from 'node:stream/consumers';
import {{ findChartPatterns }} from {json.dumps(DETECTOR.as_uri())};
const stocks = JSON.parse(await text(process.stdin));
console.log(JSON.stringify(stocks.map(([open, high, low, close, earlierHigh]) =>
  findChartPatterns({{open, high, low, close, length: close.length, earlierHigh}}).map(({{id}}) => id))));
'''


def earlier_high(row, high):
    """The highest high before the bars the detector reads, or None where the all-time high is unknown."""
    record = row.get('allTimeHigh')
    if record is None or len(high) == 0:
        return None
    # A record the last three sessions did not make still stands above them.
    older = record if record > 1.001 * high.tail(3).max() else high[:-BARS].max()
    return float(older) if older == older else 0


def add_chart_patterns(rows, frame_of):
    """Adds `patterns` to every row whose history reaches the session. Without them the app shows the scans as waiting
    for the next refresh, so a failure here never holds back the release."""
    current = [row for row in rows if row.get('historyAligned')]
    # A missing price travels as null, which the detector rejects.
    bars = [[*([None if value != value else float(value) for value in frame[column].tail(BARS)] for column in COLUMNS),
             earlier_high(row, frame['High'])]
            for row, frame in ((row, frame_of(row['symbol'])) for row in current)]
    try:
        done = subprocess.run(['node', '--input-type=module', '-e', SCRIPT], input=json.dumps(bars), text=True,
                              capture_output=True, timeout=120)
        if done.returncode:
            raise RuntimeError(done.stderr.strip()[-300:])
        found = json.loads(done.stdout)
        if len(found) != len(current):
            raise RuntimeError(f'{len(found)} answers for {len(current)} stocks')
    except (OSError, subprocess.SubprocessError, ValueError, RuntimeError) as error:
        print('::warning::Chart patterns unavailable: ' + ' '.join(str(error).split()), flush=True)
        return
    for row, patterns in zip(current, found):
        row['patterns'] = patterns
