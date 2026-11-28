import { createRequire } from 'node:module';
import { expect, it } from 'vitest';
const require=createRequire(import.meta.url);
const {auditTooltips}=require('./tooltip-audit.cjs');
it('rejects labelled fields and FormField without HelpTooltip text',()=>{
 expect(auditTooltips('<label>Voice<input /></label>', 'fixture.tsx')).toHaveLength(1);
 expect(auditTooltips('<Field label="Voice"><input /></Field>', 'fixture.tsx')).toHaveLength(1);
 expect(auditTooltips('<FormField label="Voice"><input /></FormField>', 'fixture.tsx')).toHaveLength(1);
 expect(auditTooltips('<input aria-label="Voice"/>','fixture.tsx')).toHaveLength(1);
 expect(auditTooltips('<label htmlFor="voice">Voice</label><input id="voice"/>','fixture.tsx')).toHaveLength(1);
});
it('accepts help only when it supplies text for the same field',()=>{
 expect(auditTooltips('<label>Voice<HelpTooltip content="Select the speaking voice."/><select /></label>','fixture.tsx')).toEqual([]);
 expect(auditTooltips('<Field label="Voice" help="Select the voice."><input /></Field>', 'fixture.tsx')).toEqual([]);
 expect(auditTooltips('<label>Voice<HelpTooltip content=""/><select /></label>','fixture.tsx')).toHaveLength(1);
 expect(auditTooltips('<><label>Voice<input /></label><label>Rate<HelpTooltip content="Rate help"/><input /></label></>','fixture.tsx')).toHaveLength(1);
});
