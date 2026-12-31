import { expect, it } from 'vitest';
import { findChartPatterns, type ChartPatternId, type PatternBars } from '../patterns/chartPatterns';

// The detector's tests, as in the app's chartPatterns.test.ts: this copy is the one the nightly release runs.
/** Daily bars whose closes run straight between the given [sessions, close] steps, each bar 1% tall. */
function bars(start: number, ...steps: [sessions: number, close: number][]) {
  const close = [start];
  for (const [sessions, target] of steps) {
    const from = close.at(-1)!;
    for (let i = 1; i <= sessions; i++) close.push(from + (target - from) * i / sessions);
  }
  return {open: close, high: close.map(value => value * 1.005), low: close.map(value => value * 0.995), close, length: close.length};
}
const ids = (input: Parameters<typeof findChartPatterns>[0]) => findChartPatterns(input).map(pattern => pattern.id);

const CONTRACTION: [number, number][] = [[80, 100], [10, 80], [10, 99], [7, 89], [8, 98], [5, 94]];
const CUP: [number, number][] = [[60, 100], [12, 84], [12, 80], [12, 81]];
const BASE: [number, number][] = [[80, 100], [12, 90], [12, 99], [12, 90], [12, 99], [8, 113]];
const HEAD = bars(120, [40, 110], [12, 92], [10, 100], [12, 84], [12, 100], [10, 92.5], [10, 101.8]);
const RECORD = bars(100, [250, 130], [30, 118], [14, 131.5]);
const QUIET = bars(90, [60, 100], [8, 100]);
QUIET.high = QUIET.high.map((value, i) => i === QUIET.length - 1 ? 100.2 : value);
it.each<[ChartPatternId, PatternBars, PatternBars]>([
  // Pullbacks of 20%, 10% and 4%; then ones that do not shrink.
  ['VCP', bars(60, ...CONTRACTION, [2, 95.5]), bars(60, [80, 100], [10, 80], [10, 99], [10, 80], [10, 98], [10, 80], [4, 90])],
  // The same base two sessions later, against one still well under its pivot.
  ['VCP_NEAR_PIVOT', bars(60, ...CONTRACTION, [3, 97]), bars(60, ...CONTRACTION, [2, 95])],
  // A level eight weeks after an advance, against the same weeks without one.
  ['FLAT_BASE', bars(60, [60, 100], [10, 92], [10, 99], [10, 92], [10, 98]), bars(95, [60, 100], [10, 92], [10, 99], [10, 92], [10, 98])],
  // A 30% pole and a small drift, against one that gives most of it back.
  ['BULL_FLAG', bars(98, [40, 100], [10, 130], [8, 125]), bars(98, [40, 100], [10, 130], [8, 108])],
  ['HIGH_TIGHT_FLAG', bars(98, [60, 100], [30, 205], [6, 185], [4, 190]), bars(98, [60, 100], [30, 170], [6, 155], [4, 160])],
  // A yearly high held for eight sessions, against a floor still falling today.
  ['DARVAS_BOX', bars(60, [140, 100], [4, 93], [5, 97]), bars(60, [140, 100], [9, 93])],
  ['TIGHT_NEAR_HIGH', bars(60, [245, 100], [8, 96], [8, 99]), bars(60, [200, 130], [45, 100], [8, 96], [8, 99])],
  // A rounded cup with a shallow handle, against a V.
  ['CUP_HANDLE', bars(60, ...CUP, [14, 99], [6, 94], [3, 96.5]), bars(60, [60, 100], [25, 80], [25, 99], [6, 94], [3, 96.5])],
  // Closed above the left rim, against one still under it.
  ['CUP_NO_HANDLE', bars(60, ...CUP, [15, 101.5]), bars(60, ...CUP, [15, 99])],
  // Closing in on a level ceiling, against a floor that is level too.
  ['ASCENDING_TRIANGLE', bars(95, [40, 100], [8, 88], [8, 100], [8, 92], [7, 100], [5, 95], [3, 97]), bars(95, [40, 100], [8, 88], [8, 100], [8, 88], [7, 100], [5, 88], [3, 94])],
  // Still inside, against a close through the floor, or the ceiling.
  ['DESCENDING_TRIANGLE', bars(95, [40, 90], [8, 102], [8, 90], [8, 98], [7, 90], [5, 95], [3, 92]), bars(95, [40, 90], [8, 102], [8, 90], [8, 98], [7, 90], [5, 95], [4, 88])],
  ['SYMMETRICAL_TRIANGLE', bars(95, [40, 103], [8, 87], [8, 100], [8, 90], [7, 97], [5, 93], [3, 95]), bars(95, [40, 103], [8, 87], [8, 100], [8, 90], [7, 97], [5, 93], [5, 101])],
  // The middle week closes 3% lower.
  ['THREE_WEEKS_TIGHT', bars(60, [120, 70], [30, 100], [5, 100.5], [5, 99.8]), bars(60, [120, 70], [30, 100], [5, 97], [5, 100])],
  // The second low is under the first.
  ['ASCENDING_BASE', bars(60, [60, 100], [8, 90], [10, 108], [8, 97], [10, 116], [8, 105], [4, 112]), bars(60, [60, 100], [8, 90], [10, 108], [8, 88], [10, 116], [8, 105], [4, 112])],
  // The second base falls back into the first.
  ['BASE_ON_BASE', bars(60, ...BASE, [10, 103], [10, 112], [8, 103], [6, 110]), bars(60, ...BASE, [10, 98], [10, 112], [8, 90], [6, 95])],
  // Closed above the high between the lows, against one still under it.
  ['DOUBLE_BOTTOM', bars(120, [40, 110], [15, 90], [12, 100], [12, 90.5], [12, 101.5]), bars(120, [40, 110], [15, 90], [12, 100], [12, 90.5], [10, 98])],
  // The middle low is only about 1% below its shoulders.
  ['INVERSE_HEAD_SHOULDERS', HEAD, bars(120, [40, 110], [12, 92], [10, 100], [12, 91], [12, 100], [10, 92.5], [10, 101.8])],
  // Closed above an old high that is the highest ever, against one with an older, higher record.
  ['BLUE_SKY', {...RECORD, earlierHigh: 0}, {...RECORD, earlierHigh: 140}],
  // Twenty-six closes under the 200-day average before the reclaim, against twelve.
  ['RECLAIM_200_DMA', bars(100, [220, 120], [15, 104], [15, 104], [3, 115]), bars(100, [220, 120], [8, 104], [6, 104], [3, 115])],
  // The last of seven level sessions is the narrowest, against one as wide as the rest.
  ['NARROW_RANGE_7', QUIET, bars(90, [60, 100], [8, 100])],
])('finds %s where the shape holds and not where it breaks', (id, match, broken) => {
  expect(ids(match)).toContain(id);
  expect(ids(broken)).not.toContain(id);
});

it('finds a flat base in a shorter stretch when a longer one fails', () => {
  // Counting the peak before the base puts the close under the middle of the range; without it, above.
  expect(ids(bars(60, [60, 100], [1, 97], [15, 93], [16, 99.2], [16, 93], [16, 96.3]))).toContain('FLAT_BASE');
});

it('rejects a head and shoulders one bar of which plunged below the head', () => {
  // The bar is also the highest since the head, so the swings do not see its low.
  const low = HEAD.low.map((value, i) => i === HEAD.length - 21 ? 70 : value);
  expect(ids({...HEAD, low})).not.toContain('INVERSE_HEAD_SHOULDERS');
});

it('calls no high an all-time one when the record before the bars is unknown', () => {
  expect(ids(RECORD)).not.toContain('BLUE_SKY');
  // A record from before the bars is the level to clear.
  expect(findChartPatterns({...RECORD, earlierHigh: 131.4}).find(({id}) => id === 'BLUE_SKY')?.pivot[1]).toBe(131.4);
  // Bars older than the detector looks at still count.
  expect(ids({...bars(150, [40, 100], [250, 130], [30, 118], [14, 131.5]), earlierHigh: 0})).not.toContain('BLUE_SKY');
});

it('waits for a session to end before calling its range the narrowest', () => {
  expect(ids({...QUIET, forming: true})).not.toContain('NARROW_RANGE_7');
});

it('keeps a fresh breakout whose first pullback is already a swing of its own', () => {
  const dip = bars(120, [40, 110], [15, 90], [12, 100], [12, 90.5], [12, 101.5], [1, 101.2]);
  // The spike and the drop back make a confirmed high after the second low.
  const spiked = {...dip, high: dip.high.map((value, i) => i === dip.length - 2 ? 115 : value), low: dip.low.map((value, i) => i === dip.length - 1 ? 100.6 : value)};
  expect(ids(spiked)).toContain('DOUBLE_BOTTOM');
});

it('compares a Darvas box with the whole year before it, however old the box', () => {
  const boxAfter = (olderHigh: number) => ids(bars(60, [25, olderHigh], [10, 75], [179, 75], [50, 100], [4, 93], [31, 97]));
  expect(boxAfter(99)).toContain('DARVAS_BOX');
  expect(boxAfter(110)).not.toContain('DARVAS_BOX');
});

it("places the shape on the given bars, with the pivot and each pullback's depth", () => {
  const input = bars(60, [200, 60], ...CONTRACTION, [2, 95.5]);
  const [vcp] = findChartPatterns(input);
  expect(vcp.id).toBe('VCP');
  expect(vcp.pivot[1]).toBe(input.high[vcp.pivot[0]]);
  expect(vcp.lines[0].every(([bar, price]) => price === input.high[bar] || price === input.low[bar])).toBe(true);
  expect(vcp.depths.map(Math.round)).toEqual([21, 11, 5]);
});

it('finds nothing on missing prices, too few bars or a stock that barely trades', () => {
  const good = bars(60, ...CONTRACTION, [2, 95.5]);
  expect(findChartPatterns({...good, low: good.low.map((value, i) => i === 100 ? 0 : value)})).toEqual([]);
  expect(findChartPatterns(bars(100, [3, 101]))).toEqual([]);
  expect(findChartPatterns({...good, high: good.close, low: good.close})).toEqual([]);
});
