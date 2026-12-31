import type { ChartPatternId } from '../patterns/chartPatterns';


export type UniverseType = 'etf' | 'mainboard' | 'nifty50' | 'nifty500' | 'midsmall400' | 'custom';

export type MatchMode = 'all' | 'any';

export type ConditionCategory =
  | 'trend'
  | 'momentum'
  | 'range'
  | 'relative_strength'
  | 'fundamentals'
  | 'liquidity';

export type ParameterType = 'number' | 'select' | 'multiselect' | 'range' | 'boolean' | 'string';

export interface ParameterSpec {
  id: string;
  label: string;
  type: ParameterType;
  defaultValue: any;
  options?: Array<{ label: string; value: any }>;
  min?: number;
  max?: number;
  step?: number;
  unit?: string;
  description?: string;
}

export interface ConditionDef {
  id: string;
  label: string;
  category: ConditionCategory;
  description: string;
  parameters: ParameterSpec[];
  requiresHistoricalData?: string[];
  supportedInAsOfDate?: boolean;
}

export interface ActiveCondition {
  instanceId: string;
  conditionId: string;
  parameters: Record<string, any>;
  isNegated?: boolean;
}

export interface ExpressionGroupNode {
  type: 'group';
  operator: MatchMode; // 'all' (AND) or 'any' (OR)
  children: ExpressionNode[];
}

export interface ExpressionConditionNode {
  type: 'condition';
  condition: ActiveCondition;
}

export type ExpressionNode = ExpressionGroupNode | ExpressionConditionNode;

export interface ScreenerRunRequest {
  symbolSearch?: string;
  announcementFilter?: import("../api/announcements").AnnouncementFilter;
  announcementSymbols?: string[];
  datasetRevision?: string;
  expressionTree: ExpressionNode;
  textQuery?: string;
  universe: UniverseType;
  customSymbols?: string[];
  asOfDate: string;
  quickFilters?: Record<string, any>;
  sort?: { field: string; direction: 'asc' | 'desc' };
  countsOnly?: boolean;
  page: number;
  pageSize: number;
}

/** One quarter's year-on-year figures: growth in %, margin in %, profit and year-ago EPS in the release's units. */
export interface EarningsQuarter {
  end: string;
  sales: number | null;
  eps: number | null;
  /** Profit growth and the year-ago base, sent for the latest quarter only. */
  pat: number | null;
  npm: number | null;
  np: number | null;
  np0: number | null;
  eps0: number | null;
  /** EPS growth from EPS, or from net profit where the share count moved. */
  epsBasis: 'EPS' | 'PAT';
}

/** A results-day session: its age in sessions, gap, move, close in range (0–1), close against open and gap still unfilled, in %. */
export interface EarningsReaction {
  age: number;
  gap: number;
  move: number;
  pos: number | null;
  vsOpen: number | null;
  unfilled: number;
}

/** As published: `q` and `reaction` are positional arrays (nexus-scanner's QUARTER_FIELDS and REACTION_FIELDS). */
export interface EarningsFacts {
  asOf: string;
  q?: Array<[string, ...(number | null)[]]>;
  behind?: number;
  taxCredit?: boolean;
  basis?: string;
  declared?: string | null;
  declaredAge?: number | null;
  reaction?: Array<(number | null)[]> | null;
  next?: string | null;
  nextTiming?: 'Pre' | 'During' | 'After' | null;
}

export interface StockRow {
  etf?: Record<string, string | number | boolean | null>;
  extended?: {
    exchange?:string | null;
    isPrimary?:boolean | null;
    primaryExchange?:string | null;
    listingSymbol?:string | null;
    asOfDate:string;
    fetchedAt:string;
    updateMode:string;
    values:Record<string, number | null>;
  };
  symbol: string;
  name: string;
  listingDate: string;
  sector: string; // "Unclassified" if missing
  industry: string; // "Unclassified" if missing
  nicheTags?: string[];
  nicheEvidence?: {tags:string[]; reviewedOn:string; exposure:'direct'|'joint_venture'|'mixed'};
  providerSector?: string | null;
  providerIndustry?: string | null;
  series: string;
  close: number;
  changePct: number;
  open: number;
  high: number;
  low: number;
  volume: number;
  rupeeVolumeCrore: number;
  rvol: number | null;
  marketCapCrore: number;
  freeFloatPct?: number | null;
  peRatio: number | null;
  epsTtm?: number | null;
  dividendYieldPct?: number | null;
  rsi14: number | null;
  adr20Pct: number | null;
  atr14: number | null;
  sma20: number | null;
  sma50: number | null;
  sma200: number | null;
  ema20: number | null;
  ema50: number | null;
  ema200: number | null;
  dist52wHighPct: number | null;
  dist52wLowPct: number | null;
  distAthPct: number | null;
  earningsDate: string | null;
  daysSinceEarnings: number | null;
  /** The Earnings scans' inputs, from nexus-scanner's earnings_signals.py (newer releases). */
  earnings?: EarningsFacts | null;
  /** Chart patterns on the latest session, from patterns/chartPatterns.ts (newer releases). */
  patterns?: readonly ChartPatternId[];
  fnoBan: boolean | null;
  isFno: boolean;
  circuitLimit: string;
  deliveryPct: number | null;
  roePct?: number | null;
  rocePct?: number | null;
  opmTtmPct?: number | null;
  debtToEquity?: number | null;
  promoterHoldingPct?: number | null;
  // Quarter-on-quarter changes in percentage points, not relative growth.
  fiiChangePctQoq?: number | null;
  diiChangePctQoq?: number | null;
  totalRevenueLakh?: number | null;
  nonCurrentAssetsLakh?: number | null;
  totalLiabilitiesLakh?: number | null;
  interestCoverage?: number | null;
  dividendPerShare?: number | null;
  vwap?: number | null;
  vwapAsOfDate?: string | null;
  allTimeHigh?: number | null;
  allTimeLow?: number | null;
  return5yPct?: number | null;
  historyMetadata?: Record<string, unknown> | null;
  financialMetadata?: Record<string, unknown> | null;
  dividendExDate?: string | null;

  financialUnitsVersion?: number | null;
  financialHistoryObservedOn?: string | null;
  ttmRevenueCrore?: number | null;
  ttmSalesCrore?: number | null;
  ttmNetProfitCrore?: number | null;
  ttmRevenueGrowthPct?: number | null;
  ttmSalesGrowthPct?: number | null;
  ttmNetProfitGrowthPct?: number | null;
  opm5YearsAgoPct?: number | null;
  debtToEquitySource?: string | null;
  pbRatio?: number | null;
  evEbitda?: number | null;
  currentRatio?: number | null;
  roaPct?: number | null;
  cwipCrore?: number | null;
  fixedAssetsCrore?: number | null;
  borrowingsCrore?: number | null;
  freeCashFlowCrore?: number | null;
  financingCashFlowCrore?: number | null;
  averageRoe3yPct?: number | null;
  averageRoa3yPct?: number | null;
  averageOpm5yPct?: number | null;
  medianSalesGrowth5yPct?: number | null;
  epsGrowth1yPct?: number | null;
  epsCagr3yPct?: number | null;
  revenueCagr3yPct?: number | null;
  fiiHoldingPct?: number | null;
  diiHoldingPct?: number | null;
  industryPeRatio?: number | null;
  publicHoldingPct?: number | null;
  numberOfShareholders?: number | null;
  faceValue?: number | null;
  totalIncomeLakh?: number | null;
  totalExpenseLakh?: number | null;
  profitBeforeTaxLakh?: number | null;
  totalTaxExpensesLakh?: number | null;
  netProfitLakh?: number | null;
  totalEquityLakh?: number | null;
  totalAssetsLakh?: number | null;
  currentAssetsLakh?: number | null;
  currentLiabilitiesLakh?: number | null;
  nonCurrentLiabilitiesLakh?: number | null;
  operatingCashFlowLakh?: number | null;
  investingCashFlowLakh?: number | null;
  netCashFlowLakh?: number | null;
  pegRatio?: number | null;
  salesGrowth5yPct?: number | null;
  epsLastYear?: number | null;
  epsTwoYearsBack?: number | null;
  surveillanceAvailable?: boolean | null;
  surveillanceAsOfDate?: string | null;
  surveillanceFetchedAt?: string | null;
  isAsm?: boolean | null;
  asmStage?: string | null;
  isGsm?: boolean | null;
  gsmStage?: string | null;
  rsRating: number | null;
  dataCompleteness: number; // 0 to 100
  // US and Market Enriched Metrics
  targetPrice?: number | null;
  targetPriceUpsidePct?: number | null;
  analystRating?: string | number | null;
  psRatio?: number | null;
  grossMarginPct?: number | null;
  netMarginPct?: number | null;
  roicPct?: number | null;
  quickRatio?: number | null;
  ltDebtToEquity?: number | null;
  beta?: number | null;
  volatilityWeekPct?: number | null;
  volatilityMonthPct?: number | null;
  floatShares?: number | null;
  sharesOutstanding?: number | null;
  epsForecastNextQuarter?: number | null;
  shortFloatPct?: number | null;
  shortRatio?: number | null;
  insiderOwnPct?: number | null;
  institutionalOwnPct?: number | null;
  insiderTransPct?: number | null;
  institutionalTransPct?: number | null;
  /** US only: Finviz's latest headlines, published as scraped (dates and figures are Finviz's display text). */
  newsFeed?: Array<{ date?: string; url?: string; title?: string; source?: string }>;
  insiderActivity?: Array<{ name?: string; relationship?: string; date?: string; transaction?: string; cost?: string; shares?: string;
    value?: string; shares_total?: string; filing_date?: string }>;
}

export interface ScreenerRunResponse {
  etfLabels?: Record<string, Record<string, string>>;
  /** The snapshot's price currency; absent on India releases (rupees). */
  currency?: string;
  resolvedSession: {
    date: string;
    sessionId: string;
    status: 'closed' | 'open';
    isHistorical: boolean;
  };
  immutableRevision: string;
  rows: StockRow[];
  matchedSymbols?: string[];
  sectorCounts?: Record<string, number>;
  matchCount: number;
  totalUniverseCount: number;
  page: number;
  pageSize: number;
  perConditionCoverage: Record<
    string,
    {
      conditionId: string;
      evaluated: number;
      matched: number;
      coveragePct: number;
    }
  >;
  unavailableDiagnostics: Array<{
    conditionId: string;
    reason: string;
    affectedCount: number;
  }>;
  warnings: string[];
}

export interface IpoCatalogue {
  records: IPORow[];
  providerStatus?: {
    checkedAt: string | null;
    state: 'complete' | 'partial' | 'retained' | 'unavailable' | 'unknown';
  };
}

export interface IPORow {
  symbol: string;
  name: string;
  isin?: string;
  securityId?: string | number;
  listingDate: string;
  listingAgeCalendarDays?: number | null;
  currentPrice: number;
  turnoverCrore: number;
  deliveryPct?: number | null;
  sector: string;
  industry: string;
  marketCapCrore: number;
  ipoDetailStatus?: { lastSuccessAt: string | null; failedEndpoints: string[] };
  anchorLockInEnd?: string | null;
  anchorLockInCalendar?: Array<{listingDate: string | null; unlockDate: string | null; tranche: number | null}> | null;
  nextAnchorLockInDate?: string | null;
  ipoResearch?: {
    issuePrice?: number | null;
    offer?: { issueSizeCrore?: number | null; freshIssueCrore?: number | null; offerForSaleCrore?: number | null };
    subscription?: { total?: number | null; retail?: number | null; nii?: number | null; institutional?: number | null };
    provider?: { listingPrice?: number | null; listingGainPct?: number | null; gmp?: number | null; gmpPct?: number | null };
    issueDetail?: {
      fetchedAt?: string | null; endpoints?: string[]; registrar?: string | null; allotmentStatus?: string | null;
      allotmentDate?: string | null; refundDate?: string | null; dematCreditDate?: string | null;
      documentCount?: number | null; timelineStatus?: string | null;
      issue?: { priceBandLow?: number | null; priceBandHigh?: number | null; lotSize?: number | null; minInvestment?: number | null; leadManagers?: string | null; totalApplications?: number | null; revenueCrore?: number | null; profitCrore?: number | null; roePct?: number | null; peAtUpper?: number | null; about?: string | null; qualityGrade?: string | null; issueType?: string | null };
      gmpHistory?: Array<{ date?: string; gmp?: number | null; gmpPct?: number | null }>;
      documents?: Array<{ label?: string; kind?: string; url?: string; note?: string }>;
      valuation?: { pe?: number | null; pb?: number | null; evEbitda?: number | null; peerMedianPe?: number | null; verdict?: string | null };
      peerAvailability?: { available?: boolean; reason?: string | null };
    };
    profile?: {
      offer?: { floorPrice?: number | null; ceilingPrice?: number | null; lotSize?: number | null; startDate?: string | null; endDate?: string | null };
      issueSize?: number | null;
      allotmentDate?: string | null;
      companyDetail?: string | null;
      financials?: Array<{ date?: string; unit?: string; revenue?: number | null; profit?: number | null }>;
      purpose?: Array<{ title?: string; description?: string; amount?: string | number; unit?: string }>;
      strengths?: Array<{ title?: string; description?: string }>;
      risks?: Array<{ title?: string; description?: string }>;
      management?: Array<{ name?: string; designation?: string }>;
      drhpUrl?: string | null;
    };
    conflicts?: Array<{ field: string; provider?: number | null; secondary?: number | null }>;
  };
  // Retained for the mock fixture; the live catalogue does not publish IPO terms.
  issuePrice?: number | null;
  listingPrice?: number | null;
  returnSinceListingPct?: number | null;
  circuitBand?: string;
  dataCompleteness?: number;
}

export interface ExplainRequest {
  expressionTree?: ExpressionNode;
  textQuery?: string;
  asOfDate: string;
}

export interface ExplainResponse {
  isValid: boolean;
  errors: string[];
  compiledExplanations: Array<{
    conditionId: string;
    humanReadableText: string;
    isDataAvailableForSession: boolean;
    unavailableReason?: string;
  }>;
  warnings: string[];
}

export interface SymbolComparisonRequest {
  symbols: string[];
}

export interface SymbolComparisonItem {
  symbol: string;
  name: string;
  sector: string;
  close: number;
  changePct: number;
  marketCapCrore: number;
  peRatio: number | null;
  rvol: number;
  rsi14: number | null;
  rsRating: number | null;
  sma50Status: string;
  isFno: boolean;
  isValid: boolean;
}

export interface SymbolComparisonResponse {
  validSymbols: SymbolComparisonItem[];
  invalidSymbols: string[];
  sessionDate: string;
  immutableRevision: string;
}

export interface RevisionCurrentResponse {
  latestSessionDate: string;
  availableSessions: Array<{ date: string; label: string; isHistorical: boolean; revision?: string }>;
  immutableRevision: string;
  mainboardUniverseCount: number;
  catalogVersion: string;
}

