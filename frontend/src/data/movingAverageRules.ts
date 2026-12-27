/** EMAs whose streak of closes on one side is published, not just their latest value. */
export const EMA_STREAK_PERIODS: readonly number[] = [9, 10, 20, 21, 50, 150, 200];
export const MA_COMPARISON_PERIODS: readonly number[] = [5, ...EMA_STREAK_PERIODS];

export const MOVING_AVERAGE_RULES = ['EMA', 'SMA'].flatMap(type =>
  [5, 10, 20, 21, 50, 150, 200].flatMap(period => ['ABOVE', 'BELOW'].map(side => ({
    value: `${side}_${type}_${period}`,
    label: `${side === 'ABOVE' ? 'Above' : 'Below'} ${period} ${type}`,
    field: `${type.toLowerCase()}${period}`,
    above: side === 'ABOVE',
  }))));

export interface MovingAverageOperand {
  value: string;
  label: string;
  field: string;
}

export const MA_OPERANDS: readonly MovingAverageOperand[] = [
  { value: 'CLOSE', label: 'Price', field: 'close' },
  ...MA_COMPARISON_PERIODS.flatMap(period => [
    { value: `EMA_${period}`, label: `${period} EMA`, field: `ema${period}` },
    { value: `SMA_${period}`, label: `${period} SMA`, field: `sma${period}` },
  ]),
];

const OPERAND_BY_VALUE = new Map(MA_OPERANDS.map(operand => [operand.value, operand]));
const LEGACY_BY_VALUE = new Map(MOVING_AVERAGE_RULES.map(rule => [rule.value, rule]));

export type MovingAverageOp = '>' | '<' | '~';

export interface ParsedMovingAverageRule {
  value: string;
  label: string;
  leftField: string;
  op: MovingAverageOp;
  rightField: string;
  pct?: number;
}

export function formatMovingAverageRuleKey(left: string, op: MovingAverageOp, right: string, pct?: number): string {
  return op === '~' ? `${left}~${pct}~${right}` : `${left}${op}${right}`;
}

/** Parses legacy `ABOVE_EMA_10`, custom `SMA_150>SMA_200`, and pinch `EMA_10~2~EMA_20` rules. */
export function parseMovingAverageRule(value: unknown): ParsedMovingAverageRule | null {
  if (typeof value !== 'string') return null;
  const legacy = LEGACY_BY_VALUE.get(value);
  if (legacy) {
    return {
      value: legacy.value,
      label: legacy.label,
      leftField: 'close',
      op: legacy.above ? '>' : '<',
      rightField: legacy.field,
    };
  }
  const trimmed = value.trim();
  const pinch = /^([A-Z0-9_]+)~(\d+(?:\.\d+)?)~([A-Z0-9_]+)$/.exec(trimmed);
  if (pinch) {
    const [, leftKey, pctRaw, rightKey] = pinch;
    const pct = Number(pctRaw);
    if (leftKey === rightKey || !Number.isFinite(pct) || pct <= 0 || pct > 100) return null;
    const left = OPERAND_BY_VALUE.get(leftKey);
    const right = OPERAND_BY_VALUE.get(rightKey);
    if (!left || !right) return null;
    return {
      value: `${left.value}~${pct}~${right.value}`,
      label: `${left.label} within ${pct}% of ${right.label}`,
      leftField: left.field,
      op: '~',
      rightField: right.field,
      pct,
    };
  }
  const match = /^([A-Z0-9_]+)([><])([A-Z0-9_]+)$/.exec(trimmed);
  if (!match) return null;
  const [, leftKey, op, rightKey] = match;
  if (leftKey === rightKey) return null;
  const left = OPERAND_BY_VALUE.get(leftKey);
  const right = OPERAND_BY_VALUE.get(rightKey);
  if (!left || !right) return null;
  return {
    value: `${left.value}${op}${right.value}`,
    label: `${left.label} ${op} ${right.label}`,
    leftField: left.field,
    op: op as '>' | '<',
    rightField: right.field,
  };
}

/** Canonicalizes comparisons so reversed operators resolve to the same predicate. */
export function canonicalMovingAverageRuleKey(value: unknown): string | null {
  const rule = parseMovingAverageRule(value);
  if (!rule) return null;
  if (rule.op === '~') return `${rule.leftField}~${rule.pct}~${rule.rightField}`;
  const left = rule.op === '<' ? rule.rightField : rule.leftField;
  const right = rule.op === '<' ? rule.leftField : rule.rightField;
  return `${left}>${right}`;
}
