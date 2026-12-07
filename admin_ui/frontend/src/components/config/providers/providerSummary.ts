export type ProviderStage = 'stt'|'llm'|'tts';
export interface StageMeasurement {provider:string;kind:ProviderStage;calls:number;measured_calls:number;median_stage_ms:number|null}
export interface ProviderSummary {
 period:string;
 full_agents:{provider:string;calls:number;measured_calls:number;median_first_reply_ms:number|null;failed_calls?:number;last_error?:string|null}[];
 modular:StageMeasurement[];
}
export function bestStageProviders(rows:StageMeasurement[]) {
 const best:Partial<Record<ProviderStage,StageMeasurement>>={};
 for(const row of rows) {
  if(row.measured_calls<=0 || row.median_stage_ms===null || !Number.isFinite(row.median_stage_ms) || row.median_stage_ms<0)continue;
  const previous=best[row.kind];
  if(!previous || row.median_stage_ms<previous.median_stage_ms!)best[row.kind]=row;
 }
 return best;
}
export function providerLatency(value:number|null|undefined, measured:number) {
 return value===null || value===undefined || !Number.isFinite(value) || measured<=0 ? 'No measured calls' : `${Math.round(value)} ms · ${measured} measured calls`;
}
