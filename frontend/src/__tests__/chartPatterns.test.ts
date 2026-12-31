import { expect, it } from 'vitest';
import { findChartPatterns, type ChartPatternId } from '../patterns/chartPatterns';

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
it.each<[ChartPatternId, ReturnType<typeof bars>, ReturnType<typeof bars>]>([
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
])('finds %s where the shape holds and not where it breaks', (id, match, broken) => {
  expect(ids(match)).toContain(id);
  expect(ids(broken)).not.toContain(id);
});

it('finds a flat base in a shorter stretch when a longer one fails', () => {
  // Counting the peak before the base puts the close under the middle of the range; without it, above.
  expect(ids(bars(60, [60, 100], [1, 97], [15, 93], [16, 99.2], [16, 93], [16, 96.3]))).toContain('FLAT_BASE');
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
