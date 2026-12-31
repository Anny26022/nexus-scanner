/**
 * Chart patterns that are complete, or still holding, on a stock's latest daily bar.
 *
 * One detector for everything: the nightly refresh runs this same file with Node to publish each row's `patterns`, the
 * live engine runs it on today's forming bar, and the chart runs it to draw the shape. So it imports nothing and uses
 * only TypeScript that Node can strip. nexus-scanner keeps an identical copy (frontend/src/patterns/chartPatterns.ts);
 * change both together.
 *
 * Every rule compares ratios, so prices may be in any unit. "Volatility" is the average true range over 50 sessions as
 * a share of the price, which lets one rule fit quiet and wild stocks.
 */
export const CHART_PATTERNS = [
  {id: 'VCP', name: 'VCP'},
  {id: 'VCP_NEAR_PIVOT', name: 'VCP near pivot'},
  {id: 'FLAT_BASE', name: 'Flat base'},
  {id: 'BULL_FLAG', name: 'Bull flag'},
  {id: 'HIGH_TIGHT_FLAG', name: 'High tight flag'},
  {id: 'DARVAS_BOX', name: 'Darvas box'},
  {id: 'TIGHT_NEAR_HIGH', name: 'Tight near 52-week high'},
  {id: 'CUP_HANDLE', name: 'Cup and handle'},
  {id: 'CUP_NO_HANDLE', name: 'Cup without handle'},
  {id: 'ASCENDING_TRIANGLE', name: 'Ascending triangle'},
  {id: 'DESCENDING_TRIANGLE', name: 'Descending triangle'},
  {id: 'SYMMETRICAL_TRIANGLE', name: 'Symmetrical triangle'},
  {id: 'THREE_WEEKS_TIGHT', name: 'Three weeks tight'},
  {id: 'ASCENDING_BASE', name: 'Ascending base'},
  {id: 'BASE_ON_BASE', name: 'Base on base'},
  {id: 'DOUBLE_BOTTOM', name: 'Double bottom'},
  {id: 'INVERSE_HEAD_SHOULDERS', name: 'Inverse head and shoulders'},
  {id: 'BLUE_SKY', name: 'Blue sky breakout'},
  {id: 'RECLAIM_200_DMA', name: '200 DMA reclaim'},
  {id: 'NARROW_RANGE_7', name: 'Narrow range 7'},
] as const;
export type ChartPatternId = typeof CHART_PATTERNS[number]['id'];

/** Daily bars, oldest first. */
export interface PatternBars {
  open: ArrayLike<number>; high: ArrayLike<number>; low: ArrayLike<number>; close: ArrayLike<number>; length: number;
  /** The highest high before these bars, 0 when they go back far enough. Unknown, no high counts as an all-time one. */
  earlierHigh?: number | null;
  /** The last bar is a session still trading, whose range says nothing yet. */
  forming?: boolean;
}
/** A bar index in the given bars, and a price. */
export type PatternPoint = readonly [bar: number, price: number];
export interface ChartPattern {
  id: ChartPatternId;
  /** What to draw: a zigzag, a box, a pole with its flag, a cup, a moving average or the two sides of a triangle. */
  lines: readonly (readonly PatternPoint[])[];
  /** The level a breakout has to clear, or has just cleared. */
  pivot: PatternPoint;
  /** Depth of the shape in percent; one built from several pullbacks or bases lists each, oldest first. */
  depths: readonly number[];
}
type Found = Omit<ChartPattern, 'id'>;

/** The year before a Darvas box, which can itself be 40 sessions old. */
const LOOKBACK = 300;

interface Window {
  open: number[]; high: number[]; low: number[]; close: number[];
  /** Index of the latest bar. */
  end: number;
  volatility: number;
}

const highestAt = ({high}: Window, from: number, to: number) => {
  let at = Math.max(0, from);
  for (let i = at; i <= to; i++) if (high[i] > high[at]) at = i;
  return at;
};
const lowestAt = ({low}: Window, from: number, to: number) => {
  let at = Math.max(0, from);
  for (let i = at; i <= to; i++) if (low[i] < low[at]) at = i;
  return at;
};
// An empty stretch has no high or low, so it never rules a pattern out by itself.
const highest = (w: Window, from: number, to: number) => to < Math.max(0, from) ? -Infinity : w.high[highestAt(w, from, to)];
const lowest = (w: Window, from: number, to: number) => to < Math.max(0, from) ? Infinity : w.low[lowestAt(w, from, to)];
const box = (from: number, to: number, top: number, bottom: number): PatternPoint[] =>
  [[from, top], [to, top], [to, bottom], [from, bottom], [from, top]];
const depth = (top: number, bottom: number) => (1 - bottom / top) * 100;
const clamp = (value: number, least: number, most: number) => Math.min(most, Math.max(least, value));
/** The straight line that fits the points best. */
function fitted(points: readonly PatternPoint[]) {
  let sumX = 0, sumY = 0, sumXX = 0, sumXY = 0;
  for (const [x, y] of points) { sumX += x; sumY += y; sumXX += x * x; sumXY += x * y; }
  const count = points.length, slope = (count * sumXY - sumX * sumY) / (count * sumXX - sumX * sumX);
  return {slope, at: (x: number) => (sumY - slope * sumX) / count + slope * x};
}
/** Average close of the last third of a stretch against its first third: 1 is level. */
function drift({close}: Window, from: number, to: number) {
  const third = Math.floor((to - from + 1) / 3);
  let early = 0, late = 0;
  for (let i = 0; i < third; i++) { early += close[from + i]; late += close[to - i]; }
  return late / early;
}

/** Average true range over the 50 bars to `end`, as a share of the price. */
function averageRange({high, low, close}: Window, end: number) {
  let range = 0;
  const from = Math.max(1, end - 49);
  for (let i = from; i <= end; i++) range += (Math.max(high[i], close[i - 1]) - Math.min(low[i], close[i - 1])) / close[i - 1];
  return range / (end - from + 1);
}

/** The last LOOKBACK bars, or null where prices are missing or the stock barely trades. */
function windowOf(bars: PatternBars): {w: Window; offset: number} | null {
  const offset = Math.max(0, bars.length - LOOKBACK), end = bars.length - offset - 1;
  if (end < 7) return null;
  const w: Window = {open: [], high: [], low: [], close: [], end, volatility: 0};
  for (let i = offset; i < bars.length; i++) {
    const open = bars.open[i], high = bars.high[i], low = bars.low[i], close = bars.close[i];
    if (!(open > 0 && high > 0 && low > 0 && close > 0)) return null;
    w.open.push(open); w.close.push(close);
    w.high.push(Math.max(open, high, close)); w.low.push(Math.min(open, low, close));
  }
  let traded = 0;
  for (let i = Math.max(0, end - 19); i <= end; i++) if (w.high[i] > w.low[i]) traded++;
  if (traded < Math.min(15, end)) return null;
  w.volatility = averageRange(w, end);
  return w.volatility > 0 ? {w, offset} : null;
}

interface Swing { at: number; price: number; top: boolean }

/** Alternating swing highs and lows, each reversed by at least `turn`. With `forming`, a low not yet reversed counts as the last one. */
function swings(w: Window, turn: number, forming = false): Swing[] {
  const found: Swing[] = [];
  let direction = 0, top = 0, bottom = 0;
  for (let i = 1; i <= w.end; i++) {
    if (direction >= 0 && w.high[i] > w.high[top]) top = i;
    if (direction <= 0 && w.low[i] < w.low[bottom]) bottom = i;
    if (direction >= 0 && i > top && w.low[i] <= w.high[top] * (1 - turn)) {
      found.push({at: top, price: w.high[top], top: true});
      direction = -1; bottom = lowestAt(w, top + 1, i);
    } else if (direction <= 0 && i > bottom && w.high[i] >= w.low[bottom] * (1 + turn)) {
      found.push({at: bottom, price: w.low[bottom], top: false});
      direction = 1; top = highestAt(w, bottom + 1, i);
    }
  }
  if (forming && direction < 0) found.push({at: bottom, price: w.low[bottom], top: false});
  return found;
}

/** Volatility contraction: two to four pullbacks under one ceiling, each clearly shallower than the one before. */
function vcp(w: Window): Found | null {
  const {end, close, volatility} = w;
  if (end < 50) return null;
  const now = close[end];
  let average = 0;
  for (let i = end - 49; i <= end; i++) average += close[i] / 50;
  if (now < average) return null;
  const zigzags = [1.5, 2.25, 3].map(times => swings(w, clamp(times * volatility, 0.02, 0.07), true));
  for (const count of [4, 3, 2]) for (const zigzag of zigzags) {
    const points = zigzag.slice(-2 * count);
    if (points.length < 2 * count || !points[0].top) continue;
    const tops = points.filter(point => point.top), lows = points.filter(point => !point.top);
    const depths = tops.map((top, i) => 1 - lows[i].price / top.price);
    const first = tops[0], lastTop = tops[count - 1], lastLow = lows[count - 1], length = end - first.at;
    if (depths[0] < Math.max(0.07, 2.5 * volatility) || depths[0] > 0.35 || depths[count - 1] > 0.1) continue;
    // Two pullbacks alone need a stronger contraction to count.
    if (depths.some((value, i) => i > 0 && value > (count === 2 ? 0.65 : 0.8) * depths[i - 1])) continue;
    if (lows.some((low, i) => i > 0 && low.price <= 0.99 * lows[i - 1].price)) continue;
    if (tops.some(top => top.price > 1.03 * first.price) || lastTop.price < 0.92 * first.price) continue;
    if (length < 15 || length > 130 || first.at < 15 || end - lastLow.at > 15 || end - lastTop.at < 4) continue;
    if (now < lastLow.price + 0.25 * (lastTop.price - lastLow.price) || highest(w, lastLow.at, end) > 1.02 * lastTop.price) continue;
    // It has to follow an advance, and start from its high.
    if (first.price / lowest(w, first.at - 90, first.at - 1) < 1.2 || highest(w, first.at - 90, first.at - 1) > 1.03 * first.price) continue;
    if (first.at >= 126 && first.price < 1.2 * close[first.at - 126]) continue;
    return {lines: [points.map(point => [point.at, point.price] as const)], pivot: [lastTop.at, lastTop.price], depths: depths.map(value => value * 100)};
  }
  return null;
}

interface Range { start: number; top: number; bottom: number }

/** Each stretch ending at `end` that stays within `deepest` and starts near its high, longest first. */
function* ranges(w: Window, end: number, longest: number, shortest: number, deepest: number): Generator<Range> {
  for (let start = Math.max(0, end - longest + 1); start <= end - shortest + 1; start++) {
    const top = highest(w, start, end), bottom = lowest(w, start, end);
    if (1 - bottom / top <= deepest && w.high[start] >= 0.96 * top) yield {start, top, bottom};
  }
}

/** Five to thirteen quiet weeks within 15%, after a 20% advance, ending level and in the upper half. */
function flatBase(w: Window): Found | null {
  const {end, close} = w;
  if (end < 60) return null;
  for (const {start, top, bottom} of ranges(w, end, 65, 25, 0.15)) {
    if (start < 20 || top / lowest(w, start - 60, start - 1) < 1.2 || highest(w, start - 120, start - 1) > 1.01 * top) continue;
    if (Math.abs(drift(w, start, end) - 1) > 0.06 || close[end] < (top + bottom) / 2) continue;
    return {lines: [box(start, end, top, bottom)], pivot: [highestAt(w, start, end), top], depths: [depth(top, bottom)]};
  }
  return null;
}

/** The bar from `from` to `to` whose body sits lowest: where a flag's pole starts. */
function poleStart({open, close}: Window, from: number, to: number) {
  const body = (i: number) => Math.min(open[i], close[i]);
  let at = Math.max(0, from);
  for (let i = at; i <= to; i++) if (body(i) < body(at)) at = i;
  return {at, price: body(at)};
}

/** A sharp climb of up to three weeks, then a short, narrow drift that gives back at most half of it. */
function bullFlag(w: Window): Found | null {
  const {end, high, low, close, volatility} = w;
  if (end < 30) return null;
  const tip = highestAt(w, end - 20, end - 4), top = high[tip];
  if (top < highest(w, tip - 15, end)) return null;
  const pole = poleStart(w, tip - 15, tip - 2), climb = top - pole.price;
  if (top / pole.price - 1 < Math.max(0.15, 6 * volatility)) return null;
  let peak = high[pole.at];
  for (let i = pole.at + 1; i <= tip; i++) {
    peak = Math.max(peak, high[i]);
    if (close[i] > 1.3 * close[i - 1] || peak - low[i] > 0.4 * climb) return null;
  }
  const bottom = lowest(w, tip + 1, end), givenBack = (top - bottom) / climb;
  if (givenBack > 0.5 || givenBack * (tip - pole.at) > end - tip) return null;
  // The flag's channel: a line fitted to its closes, moved out to its furthest high and low.
  const {slope, at: middle} = fitted(close.slice(tip + 1).map((price, i) => [tip + 1 + i, price]));
  if (slope * (end - tip) > 0.01 * top) return null;
  let above = 0, below = 0;
  for (let i = tip + 1; i <= end; i++) { above = Math.max(above, high[i] - middle(i)); below = Math.max(below, middle(i) - low[i]); }
  if (above + below > 0.5 * climb) return null;
  return {lines: [[[pole.at, pole.price], [tip, top]], [[tip, middle(tip) + above], [end, middle(end) + above]],
    [[tip, middle(tip) - below], [end, middle(end) - below]]], pivot: [tip, top], depths: [depth(top, bottom)]};
}

/** A climb of at least 90% inside eight weeks, then a flag no deeper than 25%. */
function highTightFlag(w: Window): Found | null {
  const {end, high, close} = w;
  if (end < 70) return null;
  const tip = highestAt(w, end - 30, end), top = high[tip];
  if (end - tip < 8) return null;
  const pole = poleStart(w, tip - 40, tip - 1);
  if (top / pole.price < 1.9) return null;
  // One huge day is news, not a run.
  for (let i = pole.at + 1; i <= tip; i++) if (close[i] > 1.22 * close[i - 1]) return null;
  const bottom = lowest(w, tip + 1, end);
  if (1 - bottom / top > 0.25 || close[end] < lowest(w, tip + 1, end - 1) || highest(w, pole.at - 130, pole.at - 1) >= top) return null;
  return {lines: [[[pole.at, pole.price], [tip, top]], box(tip, end, top, bottom)], pivot: [tip, top], depths: [depth(top, bottom)]};
}

/** A new yearly high (since listing, for a younger stock) that has stood for six sessions, over a low that has held for three, no more than 12% apart. */
function darvasBox(w: Window): Found | null {
  const {end, high, low} = w;
  if (end < 130) return null;
  const start = highestAt(w, end - 40, end), top = high[start];
  if (end - start < 6 || top < highest(w, start - 250, start - 1)) return null;
  let floor = start + 1;
  for (let i = start + 2; i <= end; i++) if (low[i] < low[floor]) {
    if (i - floor > 3) return null;
    floor = i;
  }
  const bottom = low[floor];
  if (end - floor < 3 || 1 - bottom / top > 0.12 || top / lowest(w, start - 60, start - 1) < 1.2) return null;
  return {lines: [box(start, end, top, bottom)], pivot: [start, top], depths: [depth(top, bottom)]};
}

/** Two to eight weeks within 8%, right under the 52-week high. */
function tightNearHigh(w: Window): Found | null {
  const {end, high, low, close} = w;
  if (end < 252) return null;
  let top = high[end], bottom = low[end], start = end;
  for (let i = end - 1; i >= end - 39; i--) {
    const nextTop = Math.max(top, high[i]), nextBottom = Math.min(bottom, low[i]);
    if (1 - nextBottom / nextTop > 0.08) break;
    top = nextTop; bottom = nextBottom; start = i;
  }
  if (end - start < 9 || top < 0.95 * highest(w, end - 250, end) || close[end] < (top + bottom) / 2) return null;
  return {lines: [box(start, end, top, bottom)], pivot: [highestAt(w, start, end), top], depths: [depth(top, bottom)]};
}

/** The bowl between a left rim and the bar where price is back at that level, or null when it is a dip, a V or a slide. */
function cup(w: Window, rim: number, right: number): {bottom: number; depth: number} | null {
  const {high, low, close} = w, top = high[rim], width = right - rim;
  if (top < highest(w, rim - 5, rim + 5) || top / lowest(w, rim - 70, rim - 1) < 1.25) return null;
  const bottom = lowestAt(w, rim + 1, right - 1), deep = 1 - low[bottom] / top, middle = (bottom - rim) / width;
  if (deep < 0.12 || deep > 0.35 || middle < 0.25 || middle > 0.75) return null;
  // Rounded, not a V: enough closes in its lower third or so.
  const inside = close.slice(rim + 1, right), floor = Math.min(...inside);
  return inside.filter(price => price <= floor + 0.35 * (top - floor)).length < 0.42 * width ? null : {bottom, depth: deep};
}

/** A cup's outline: two half parabolas that meet at its low. */
const bowl = ({low}: Window, [left, leftPrice]: PatternPoint, bottom: number, [right, rightPrice]: PatternPoint): PatternPoint[] =>
  Array.from({length: right - left + 1}, (_, i) => {
    const bar = left + i, [edge, price] = bar < bottom ? [left, leftPrice] : [right, rightPrice];
    return [bar, low[bottom] + (price - low[bottom]) * ((bar - bottom) / (edge - bottom)) ** 2];
  });

/** A rounded cup of five weeks to six months, then a shallow handle in its upper half, with price no more than 3% past the right rim. */
function cupHandle(w: Window): Found | null {
  const {end, high, low, close, volatility} = w;
  if (end < 60) return null;
  const right = highestAt(w, end - 30, end - 5), top = high[right], dip = lowestAt(w, right + 1, end), handle = 1 - low[dip] / top;
  if (handle < Math.max(0.015, 0.5 * volatility) || handle > 0.15) return null;
  if (highest(w, right + 1, end) > 1.03 * top || close[end] < low[dip] + 0.25 * (top - low[dip])) return null;
  for (let rim = right - 25; rim >= Math.max(10, right - 130); rim--) {
    if (top / high[rim] < 0.9 || top / high[rim] > 1.05 || highest(w, rim + 1, right - 1) > Math.max(high[rim], top)) continue;
    const found = cup(w, rim, right);
    if (!found || handle > 0.5 * found.depth || low[dip] < (low[found.bottom] + top) / 2) continue;
    // One jump is news, not a cup.
    const height = high[rim] - Math.min(...close.slice(rim + 1, right));
    if (close.slice(rim + 1, right + 1).some((price, i) => Math.abs(price - close[rim + i]) > 0.4 * height)) continue;
    return {lines: [bowl(w, [rim, high[rim]], found.bottom, [right, top]), [[right, top], [dip, low[dip]], [end, close[end]]]],
      pivot: [right, top], depths: [found.depth * 100, handle * 100]};
  }
  return null;
}

/** The first close above a line after `from`, if it came in the last three sessions and price is not far past the line; else -1. */
function breakout({end, close, volatility}: Window, from: number, line: (bar: number) => number) {
  let at = from + 1;
  while (at <= end && close[at] <= line(at)) at++;
  return at <= end && end - at <= 2 && at - from <= 45 && close[end] > line(end) && close[end] <= line(end) * (1 + Math.max(0.05, 2 * volatility)) ? at : -1;
}

/** The same cup, closed above its left rim within the last three sessions without stopping for a handle. */
function cupNoHandle(w: Window): Found | null {
  const {end, high, close, volatility} = w;
  if (end < 60) return null;
  for (let rim = end - 30; rim >= Math.max(10, end - 130); rim--) {
    const top = high[rim];
    if (close[end] <= top || close[end - 3] > top || close[end] > top * (1 + Math.max(0.05, 2 * volatility))) continue;
    let out = end;
    while (close[out - 1] > top) out--;
    if (highest(w, rim + 1, out - 1) > 1.01 * top) continue;
    const found = cup(w, rim, out);
    if (!found) continue;
    const pause = highestAt(w, out - 12, out - 2);
    if (high[pause] >= 0.95 * top && 1 - lowest(w, pause + 1, out - 1) / high[pause] > Math.max(0.04, 1.5 * volatility)) continue;
    return {lines: [bowl(w, [rim, top], found.bottom, [out, top])], pivot: [rim, top], depths: [found.depth * 100]};
  }
  return null;
}

/** Five to nine swings between two lines that close in on each other, with price still inside. */
function triangle(w: Window): {id: ChartPatternId; found: Found} | null {
  const {end, close, volatility} = w, points = swings(w, clamp(2 * volatility, 0.02, 0.06));
  const slack = Math.max(0.012, 0.6 * volatility), level = Math.max(0.015, 0.6 * volatility), tilted = Math.max(0.035, 1.5 * volatility);
  for (let count = Math.min(9, points.length); count >= 5; count--) {
    const touches = points.slice(-count), start = touches[0].at, length = end - start;
    if (length < 20 || length > 130 || end - touches[count - 1].at > Math.max(12, 0.4 * length) || touches[1].at - start > 0.35 * length) continue;
    const side = (top: boolean) => fitted(touches.filter(point => point.top === top).map(point => [point.at, point.price])).at;
    const upper = side(true), lower = side(false), opening = upper(start) - lower(start), width = upper(end) - lower(end);
    if (opening / lower(start) < Math.max(0.06, 3 * volatility) || width <= 0.15 * opening || width > 0.65 * opening) continue;
    if (touches.some(({at, price, top}) => Math.abs(price - (top ? upper : lower)(at)) > slack * price)) continue;
    if (close[end] > upper(end) || close[end] < lower(end)) continue;
    if (close.slice(start).some((price, i) => price > upper(start + i) * (1 + slack) || price < lower(start + i) * (1 - slack))) continue;
    const ceiling = upper(end) / upper(start) - 1, floor = lower(end) / lower(start) - 1;
    const id = Math.abs(ceiling) <= level && floor >= tilted ? 'ASCENDING_TRIANGLE' : Math.abs(floor) <= level && ceiling <= -tilted ? 'DESCENDING_TRIANGLE'
      : ceiling <= -tilted && floor >= tilted ? 'SYMMETRICAL_TRIANGLE' : null;
    if (id) return {id, found: {lines: [[[start, upper(start)], [end, upper(end)]], [[start, lower(start)], [end, lower(end)]]],
      pivot: [end, upper(end)], depths: [depth(upper(start), lower(start))]}};
  }
  return null;
}

/** Three closes a week apart, each within 1.5% of the one before, after a 25% advance and near the six-month high. */
function threeWeeksTight(w: Window): Found | null {
  const {end, high, close} = w;
  if (end < 60) return null;
  const start = end - 10, [first, second, third] = [close[start], close[end - 5], close[end]], closes = close.slice(start);
  const top = Math.max(...closes), bottom = Math.min(...closes);
  if (Math.abs(second / first - 1) > 0.015 || Math.abs(third / second - 1) > 0.015 || top > 1.04 * bottom) return null;
  if (first / lowest(w, end - 50, start - 1) < 1.25 || third < 0.95 * highest(w, end - 120, end)) return null;
  const peak = highestAt(w, start, end);
  return {lines: [box(start, end, top, bottom)], pivot: [peak, high[peak]], depths: [depth(top, bottom)]};
}

/** Three pullbacks of 6% to 22% on the way up, each with a higher high and a higher low than the last. */
function ascendingBase(w: Window): Found | null {
  const {end, close, volatility} = w, points = swings(w, clamp(2 * volatility, 0.04, 0.06)).slice(-6);
  if (points.length < 6 || !points[0].top) return null;
  if (points.some((point, i) => i > 1 && point.price < 1.01 * points[i - 2].price)) return null;
  const tops = points.filter(point => point.top), lows = points.filter(point => !point.top);
  const depths = tops.map((top, i) => depth(top.price, lows[i].price)), start = tops[0], top = tops[2], low = lows[2];
  if (depths.some(value => value < 6 || value > 22) || tops.some((next, i) => i > 0 && next.price > 1.3 * lows[i - 1].price)) return null;
  if (end - start.at < 35 || end - start.at > 130 || start.price / lowest(w, start.at - 60, start.at - 1) < 1.2) return null;
  if (highest(w, low.at, end) > 1.02 * top.price || close[end] < low.price + 0.4 * (top.price - low.price)) return null;
  return {lines: [[...points.map(point => [point.at, point.price] as const), [end, close[end]]]], pivot: [top.at, top.price], depths};
}

/** Two level bases of four weeks or more, the second resting on top of the first. Each is taken at its longest, so one long base is not cut in two. */
function baseOnBase(w: Window): Found | null {
  const {end, close} = w;
  if (end < 120) return null;
  const [second] = ranges(w, end, 60, 20, 0.2);
  if (!second || close[end] < (second.top + second.bottom) / 2) return null;
  for (const gap of [1, 6, 11, 16]) {
    const last = second.start - gap, [first] = ranges(w, last, 65, 20, 0.2);
    if (!first || first.start < 20 || first.top / lowest(w, first.start - 60, first.start - 1) < 1.2) continue;
    if (second.bottom < 0.93 * first.top || second.bottom > 1.05 * first.top || second.top < 1.03 * first.top || second.top > 1.2 * first.top) continue;
    if (drift(w, first.start, last) < 0.94 || close[last] < (first.top + first.bottom) / 2 || lowest(w, last + 1, second.start - 1) < first.bottom) continue;
    return {lines: [box(first.start, last, first.top, first.bottom), box(second.start, end, second.top, second.bottom)],
      pivot: [highestAt(w, second.start, end), second.top], depths: [first, second].map(({top, bottom}) => depth(top, bottom))};
  }
  return null;
}

/** The last bar in the 60 before `before` whose high reached the line: where the fall into a bottom began. */
function fallFrom({high}: Window, before: number, line: (bar: number) => number) {
  for (let i = before - 1; i >= Math.max(0, before - 60); i--) if (high[i] >= line(i)) return i;
  return -1;
}

/** The latest `count` swings that end in a low. A high confirmed since may be the breakout's own. */
const toLastLow = (points: Swing[], count: number) => (points[points.length - 1]?.top ? points.slice(0, -1) : points).slice(-count);

/** Two lows at about one level, and a close above the high between them within the last three sessions. */
function doubleBottom(w: Window): Found | null {
  const {volatility} = w;
  for (const times of [4, 3, 2]) {
    const points = toLastLow(swings(w, clamp(times * volatility, 0.03, 0.15)), 3), [first, middle, second] = points;
    if (points.length < 3 || first.top) continue;
    const bottom = Math.min(first.price, second.price), width = second.at - first.at;
    if (Math.abs(first.price - second.price) > clamp(1.5 * volatility, 0.02, 0.04) * Math.max(first.price, second.price)) continue;
    // A swing skips the low of a bar that is also its high; a bar like that must not undercut the shape.
    if (lowest(w, first.at, w.end) < bottom) continue;
    if (width < 15 || width > 100 || middle.price / bottom - 1 < Math.max(0.06, 3 * volatility)) continue;
    const neckline = () => middle.price, start = fallFrom(w, first.at, neckline), out = breakout(w, second.at, neckline);
    if (start < 0 || out < 0) continue;
    return {lines: [[[start, middle.price], ...points.map(point => [point.at, point.price] as const), [out, middle.price]]],
      pivot: [middle.at, middle.price], depths: [depth(middle.price, bottom)]};
  }
  return null;
}

/** A low between two higher, similar lows, and a close above the line over them within the last three sessions. */
function inverseHeadShoulders(w: Window): Found | null {
  const {end, volatility} = w;
  for (const times of [3, 2]) {
    const points = toLastLow(swings(w, clamp(times * volatility, 0.025, 0.12)), 5), [left, peak1, head, peak2, right] = points;
    if (points.length < 5 || left.top) continue;
    const width = right.at - left.at, balance = (head.at - left.at) / (right.at - head.at);
    if (lowest(w, left.at, end) < head.price || width < 20 || width > 140 || balance < 0.4 || balance > 2.5) continue;
    if (head.price >= Math.min(left.price, right.price) * (1 - Math.max(0.03, 1.5 * volatility))) continue;
    if (Math.abs(left.price - right.price) > clamp(2.5 * volatility, 0.04, 0.08) * Math.max(left.price, right.price)) continue;
    if (Math.abs(peak1.price - peak2.price) > clamp(3 * volatility, 0.05, 0.1) * Math.max(peak1.price, peak2.price)) continue;
    const neckline = fitted([[peak1.at, peak1.price], [peak2.at, peak2.price]]).at, over = neckline(head.at), height = over - head.price;
    // A level neckline, and a head that is about the low of the whole fall.
    if (Math.abs(neckline(end) - neckline(left.at)) > 0.6 * height || head.price > lowest(w, left.at - 60, left.at - 1) + height / 3) continue;
    const start = fallFrom(w, left.at, bar => Math.max(neckline(bar), over + 0.15 * height)), out = breakout(w, right.at, neckline);
    if (start < 0 || out < 0) continue;
    return {lines: [[[start, neckline(start)], ...points.map(point => [point.at, point.price] as const), [out, neckline(out)]], [[start, neckline(start)], [end, neckline(end)]]],
      pivot: [end, neckline(end)], depths: [depth(over, head.price)]};
  }
  return null;
}

/** A close above every earlier high within the last three sessions, still holding, after a month without a close above the old one. */
function blueSky(w: Window, earlierHigh: number): Found | null {
  const {end, high, close, volatility} = w;
  if (end < 250) return null;
  for (let out = end - 2; out <= end; out++) {
    const start = highestAt(w, 0, out - 20), level = Math.max(earlierHigh, highest(w, 0, out - 1)), old = Math.max(earlierHigh, high[start]);
    if (close[out] <= level) continue;
    if (close.slice(out - 19, out).some(price => price > old)) return null;
    if (close.slice(out).some(price => price <= level) || close[end] > level * (1 + Math.max(0.06, 2.5 * volatility))) return null;
    return {lines: [], pivot: [start, level], depths: [depth(level, lowest(w, start, out))]};
  }
  return null;
}

/** Back above the 200-day average within the last three sessions, after at least twenty closes under it. */
function reclaim200(w: Window): Found | null {
  const {end, close} = w;
  if (end < 222) return null;
  const totals = [0];
  for (const price of close) totals.push(totals[totals.length - 1] + price);
  const average = (bar: number) => (totals[bar + 1] - totals[bar - 199]) / 200, under = (bar: number) => close[bar] <= average(bar);
  let out = end;
  while (out > end - 3 && !under(out)) out--;
  let start = ++out;
  while (start > 199 && under(start - 1)) start--;
  if (out > end || out - start < 20 || close[end] > 1.08 * average(end)) return null;
  const from = Math.max(199, end - 45);
  return {lines: [Array.from({length: end - from + 1}, (_, i): PatternPoint => [from + i, average(from + i)])],
    pivot: [end, average(end)], depths: [depth(average(out), lowest(w, start, out))]};
}

/** Seven sessions side by side in one narrow band, the last with the smallest range of them. */
function narrowRange7(w: Window, end: number): Found | null {
  const {high, low, close} = w, start = end - 6, range = (bar: number) => high[bar] - low[bar];
  if (start < 0 || range(end) <= 0) return null;
  for (let i = start; i < end; i++) if (range(i) <= range(end)) return null;
  // One bar may stick out a little at either side.
  const day = averageRange(w, end) * close[end], tops = high.slice(start, end + 1).sort((a, b) => b - a), lows = low.slice(start, end + 1).sort((a, b) => a - b);
  if (tops[1] - lows[1] > 1.2 * day || tops[0] - tops[1] > 0.5 * day || lows[1] - lows[0] > 0.5 * day) return null;
  return {lines: [box(start, end, tops[1], lows[1])], pivot: [highestAt(w, start, end), tops[0]], depths: [depth(tops[1], lows[1])]};
}

/** Every pattern on the latest bar, in CHART_PATTERNS order. */
export function findChartPatterns(bars: PatternBars): ChartPattern[] {
  const latest = windowOf(bars);
  if (!latest) return [];
  const {w, offset} = latest, contraction = vcp(w), wedge = triangle(w);
  let earlierHigh = bars.earlierHigh ?? Infinity;
  for (let i = 0; i < offset; i++) earlierHigh = Math.max(earlierHigh, bars.high[i]);
  const wedged = (id: ChartPatternId) => wedge?.id === id ? wedge.found : null;
  const found: Record<ChartPatternId, Found | null> = {
    VCP: contraction,
    VCP_NEAR_PIVOT: contraction && w.close[w.end] >= 0.97 * contraction.pivot[1] ? contraction : null,
    FLAT_BASE: flatBase(w), BULL_FLAG: bullFlag(w), HIGH_TIGHT_FLAG: highTightFlag(w), DARVAS_BOX: darvasBox(w), TIGHT_NEAR_HIGH: tightNearHigh(w),
    CUP_HANDLE: cupHandle(w), CUP_NO_HANDLE: cupNoHandle(w), THREE_WEEKS_TIGHT: threeWeeksTight(w), ASCENDING_BASE: ascendingBase(w), BASE_ON_BASE: baseOnBase(w),
    ASCENDING_TRIANGLE: wedged('ASCENDING_TRIANGLE'), DESCENDING_TRIANGLE: wedged('DESCENDING_TRIANGLE'), SYMMETRICAL_TRIANGLE: wedged('SYMMETRICAL_TRIANGLE'),
    DOUBLE_BOTTOM: doubleBottom(w), INVERSE_HEAD_SHOULDERS: inverseHeadShoulders(w),
    BLUE_SKY: blueSky(w, earlierHigh), RECLAIM_200_DMA: reclaim200(w), NARROW_RANGE_7: narrowRange7(w, bars.forming ? w.end - 1 : w.end),
  };
  const placed = ([bar, price]: PatternPoint): PatternPoint => [bar + offset, price];
  return CHART_PATTERNS.flatMap(({id}) => {
    const shape = found[id];
    return shape ? [{id, lines: shape.lines.map(line => line.map(placed)), pivot: placed(shape.pivot), depths: shape.depths}] : [];
  });
}
