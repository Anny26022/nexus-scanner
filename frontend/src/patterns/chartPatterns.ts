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
] as const;
export type ChartPatternId = typeof CHART_PATTERNS[number]['id'];

/** Daily bars, oldest first. */
export interface PatternBars {
  open: ArrayLike<number>; high: ArrayLike<number>; low: ArrayLike<number>; close: ArrayLike<number>; length: number;
}
/** A bar index in the given bars, and a price. */
export type PatternPoint = readonly [bar: number, price: number];
export interface ChartPattern {
  id: ChartPatternId;
  /** What to draw: a zigzag, a box, or a pole with its flag. */
  lines: readonly (readonly PatternPoint[])[];
  /** The high a breakout has to clear. */
  pivot: PatternPoint;
  /** Depth of the base in percent; a VCP lists each pullback, oldest first. */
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
  let range = 0;
  const from = Math.max(1, end - 49);
  for (let i = from; i <= end; i++) range += (Math.max(w.high[i], w.close[i - 1]) - Math.min(w.low[i], w.close[i - 1])) / w.close[i - 1];
  w.volatility = range / (end - from + 1);
  return w.volatility > 0 ? {w, offset} : null;
}

interface Swing { at: number; price: number; top: boolean }

/** Alternating swing highs and lows, each reversed by at least `turn`; a low still forming counts as the last one. */
function swings(w: Window, turn: number): Swing[] {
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
  if (direction < 0) found.push({at: bottom, price: w.low[bottom], top: false});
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
  const zigzags = [1.5, 2.25, 3].map(times => swings(w, Math.min(0.07, Math.max(0.02, times * volatility))));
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

/** Five to thirteen quiet weeks within 15%, after a 20% advance, ending level and in the upper half. */
function flatBase(w: Window): Found | null {
  const {end, high, close} = w;
  if (end < 60) return null;
  for (let length = 65; length >= 25; length--) {
    const start = end - length + 1;
    if (start < 0) continue;
    const top = highest(w, start, end), bottom = lowest(w, start, end);
    if (1 - bottom / top > 0.15 || high[start] < 0.96 * top) continue;
    if (start < 20 || top / lowest(w, start - 60, start - 1) < 1.2 || highest(w, start - 120, start - 1) > 1.01 * top) continue;
    const third = Math.floor(length / 3);
    let early = 0, late = 0;
    for (let i = 0; i < third; i++) { early += close[start + i]; late += close[end - i]; }
    if (Math.abs(late / early - 1) > 0.06 || close[end] < (top + bottom) / 2) continue;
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
  const count = end - tip;
  let sumX = 0, sumY = 0, sumXX = 0, sumXY = 0;
  for (let i = tip + 1; i <= end; i++) { sumX += i; sumY += close[i]; sumXX += i * i; sumXY += i * close[i]; }
  const slope = (count * sumXY - sumX * sumY) / (count * sumXX - sumX * sumX);
  const middle = (i: number) => (sumY - slope * sumX) / count + slope * i;
  if (slope * count > 0.01 * top) return null;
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

/** Every pattern on the latest bar, in CHART_PATTERNS order. */
export function findChartPatterns(bars: PatternBars): ChartPattern[] {
  const latest = windowOf(bars);
  if (!latest) return [];
  const {w, offset} = latest, contraction = vcp(w);
  const found: Record<ChartPatternId, Found | null> = {
    VCP: contraction,
    VCP_NEAR_PIVOT: contraction && w.close[w.end] >= 0.97 * contraction.pivot[1] ? contraction : null,
    FLAT_BASE: flatBase(w), BULL_FLAG: bullFlag(w), HIGH_TIGHT_FLAG: highTightFlag(w), DARVAS_BOX: darvasBox(w), TIGHT_NEAR_HIGH: tightNearHigh(w),
  };
  const placed = ([bar, price]: PatternPoint): PatternPoint => [bar + offset, price];
  return CHART_PATTERNS.flatMap(({id}) => {
    const shape = found[id];
    return shape ? [{id, lines: shape.lines.map(line => line.map(placed)), pivot: placed(shape.pivot), depths: shape.depths}] : [];
  });
}
