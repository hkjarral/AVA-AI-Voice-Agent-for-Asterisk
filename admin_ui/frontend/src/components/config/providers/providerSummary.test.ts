import { describe, expect, it } from 'vitest';
import { bestStageProviders, providerLatency, type ProviderSummary } from './providerSummary';
const summary: ProviderSummary = {period:'all',full_agents:[{provider:'voice',calls:9,measured_calls:4,median_first_reply_ms:250}],modular:[
 {provider:'unmeasured',kind:'stt',calls:8,measured_calls:0,median_stage_ms:0},
 {provider:'recogniser',kind:'stt',calls:8,measured_calls:7,median_stage_ms:180},
 {provider:'writer',kind:'llm',calls:8,measured_calls:6,median_stage_ms:80},
 {provider:'unknown',kind:'tts',calls:8,measured_calls:0,median_stage_ms:null},
]};
describe('provider measured latency',()=>{
 it('compares measured providers within each stage only',()=>{expect(bestStageProviders(summary.modular)).toEqual({stt:summary.modular[1],llm:summary.modular[2]});});
 it('preserves missing measurements instead of manufacturing zero latency',()=>{
  expect(providerLatency(null,0)).toBe('No measured calls');
  expect(providerLatency(0,0)).toBe('No measured calls');
  expect(providerLatency(250,4)).toBe('250 ms · 4 measured calls');
 });
});
