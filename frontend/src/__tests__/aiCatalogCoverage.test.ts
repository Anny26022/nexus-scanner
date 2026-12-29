import {describe,expect,it} from 'vitest';
import {createAiFilterCatalog} from '../api/aiFilterCatalog';
import {validateAiScreenResult} from '../api/aiScreenerContract';
import {isAvailableCondition} from '../utils/filterAvailability';
import {conditionValidationError} from '../utils/conditionValidation';
import {FILTER_CONDITION_CATALOG} from '../data/conditionCatalog';
import {PRESET_CATALOG} from '../data/presetCatalog';
import {availableFilterParameters} from '../utils/filterAvailability';
import {extendedMetrics} from '../data/extendedMetrics';
import {EARNINGS_KINDS} from '../api/earningsConditions';

const choices={SECTOR:['BANKS','INFORMATION TECHNOLOGY'],INDUSTRY:['PRIVATE BANKS','SOFTWARE'],SERIES:['EQ','BE'],
  PRICE_BAND:['2','5','10','20','NO BAND'],INDEX_MEMBERSHIP:['NIFTY 50','NIFTY 500'],TRADINGVIEW_METRIC:extendedMetrics.map(m=>m.id)};
const catalog=createAiFilterCatalog(choices);
const compile=(id:string,parameters:Record<string,unknown>,negated=false)=>validateAiScreenResult({name:'Audit',summary:'Audit',matchMode:'all',
  clauses:[{sourceText:'audit',status:'EXACT',conditionId:id,parameters,isNegated:negated}]},catalog);
const defaults=(def:typeof catalog[number])=>Object.fromEntries(def.parameters.map(p=>[p.id,p.defaultValue]));

it('exposes every currently available custom definition and all 43 presets',()=>{
  const expected=[...FILTER_CONDITION_CATALOG,...PRESET_CATALOG].filter(d=>availableFilterParameters(d)!==null).map(d=>d.id).sort();
  expect(catalog.map(d=>d.id).sort()).toEqual(expected);
  expect(catalog.filter(d=>d.id.startsWith('lib-'))).toHaveLength(43);
});
it('offers the Earnings filters and scans, not the two presets they replaced',()=>{
  const ids=new Set(catalog.map(d=>d.id));
  for(const id of [...EARNINGS_KINDS,'scan-earnings-results-today','scan-earnings-gap','scan-earnings-episodic-pivot','scan-earnings-eps-doublers',
    'scan-earnings-code-33','scan-earnings-eps-accelerators','scan-earnings-turnarounds']) expect(ids.has(id),id).toBe(true);
  expect(ids.has('lib-post-earnings-drift')||ids.has('lib-revenue-acceleration')).toBe(false);
});
it.each(catalog.map(d=>[d.id,d] as const))('%s: defaults survive validation with every parameter preserved',(id,def)=>{
  expect(compile(id,defaults(def)).conditionsMap.ai_0.parameters).toEqual(defaults(def));
});

const variants=catalog.flatMap(def=>{
  let combinations:Record<string,unknown>[]=[defaults(def)];
  for(const p of def.parameters){
    const values=p.type==='multiselect' ? [...(p.options??[]).map(o=>[o.value]),p.options?.map(o=>o.value)]
      : p.type==='select' ? p.options?.map(o=>o.value) : p.type==='boolean' ? [false,true]
      : p.nullable ? [p.defaultValue,null] : [p.defaultValue];
    combinations=combinations.flatMap(parameters=>(values??[]).map(value=>({...parameters,[p.id]:value})));
  }
  return combinations.map((parameters,index)=>({name:`${def.id}/${index}`,id:def.id,parameters}));
});
describe('finite enum combinations, multiselect choices and preset eligibility switches',()=>{
  it.each(variants)('$name maps exactly or is explicitly rejected by the evaluator',({id,parameters})=>{
    const active={instanceId:'audit',conditionId:id,parameters};
    const expected=isAvailableCondition(active) && !conditionValidationError({audit:active});
    const result=compile(id,parameters);
    expect(Object.keys(result.conditionsMap).length).toBe(expected?1:0);
    if(expected) expect(result.conditionsMap.ai_0.parameters).toEqual(parameters);
  });
});
it('matches the app catalogue of PR 887: 5-day averages, 1M/3M RS, RS divergence and only published windows',()=>{
  const ids=new Set(catalog.map(d=>d.id));
  for(const id of ['rs_1month','rs_3month','rs_divergence','CUSTOM_MA_COMPARE','EMA_CROSSOVER']) expect(ids.has(id),id).toBe(true);
  const windows=(id:string,parameter:string)=>catalog.find(d=>d.id===id)!.parameters.find(p=>p.id===parameter)!.options!.map(o=>o.value);
  expect(windows('PRICE_VS_SMA','period')).toEqual([5,9,10,20,21,50,150,200]);
  expect(windows('PRICE_VS_EMA','period')).toEqual([9,10,20,21,50,150,200]); // the 5-day EMA has no published streak
  expect(windows('VOLUME_VS_AVG','avgDays')).toEqual([20]);
  expect(windows('AVG_VOLUME_RATIO','recentDays')).toEqual([10,30,60]);
  expect(windows('AVG_VOLUME_RATIO','baseDays')).toEqual([30,60,90]);
  expect(Object.keys(compile('PRICE_VS_MAS',{rules:['ABOVE_SMA_5']}).conditionsMap)).toHaveLength(1);
});
it('rejects invented taxonomy values and preserves multi-sector arrays',()=>{
  expect(compile('SECTOR',{values:['BANKS','INFORMATION TECHNOLOGY']}).conditionsMap.ai_0.parameters.values).toEqual(choices.SECTOR);
  expect(compile('INDUSTRY',{values:['INVENTED INDUSTRY']}).unsupportedClauses).toHaveLength(1);
});
it('hydrates only published constants and never invents a missing threshold',()=>{
  expect(compile('VOLUME_VS_AVG',{multiple:2}).conditionsMap.ai_0.parameters).toEqual({multiple:2,avgDays:20,withinDays:1});
  expect(compile('VOLUME_VS_AVG',{}).unsupportedClauses).toHaveLength(1);
  expect(compile('VOLUME_VS_AVG',{multiple:2,avgDays:30}).unsupportedClauses).toHaveLength(1);
});
it('preserves negation for strict comparisons and rejects reversed numeric ranges',()=>{
  expect(compile('MARKETCAP',{comparison:'BELOW',valueCr:1000},true).conditionsMap.ai_0.isNegated).toBe(true);
  expect(compile('PRICE_RANGE',{minPrice:100,maxPrice:50}).unsupportedClauses).toHaveLength(1);
});
it('rejects fractional sessions even when the catalogue omits step=1',()=>{
  expect(compile('PRICE_VS_EMA',{period:200,comparison:'ABOVE',persistDays:1.5}).unsupportedClauses).toHaveLength(1);
});
