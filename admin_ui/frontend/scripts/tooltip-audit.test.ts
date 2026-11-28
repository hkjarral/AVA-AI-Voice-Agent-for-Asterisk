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
it.each([
 '<div><label><Toggle role="checkbox" checked={selected} onChange={original}/>Enabled</label><HelpTooltip content="Enable this resource."/></div>',
 '<span><label htmlFor="voice">Voice</label><input id="voice" aria-label="Voice"/><HelpTooltip content="Select the speaking voice."/></span>',
 '<div><label htmlFor={fieldId}>Voice</label><TextInput id={fieldId}/><HelpTooltip content="Select the speaking voice."/></div>',
 '<div><label htmlFor="username" className="sr-only">Username</label><HelpTooltip content="Enter your username."/><div className="relative"><div className="pointer-events-none"><User/></div><TextInput id="username"/></div></div>',
 '<div><label>Input level <meter min={0} max={1} value={level}/></label><HelpTooltip content="Observed microphone input level."/></div>',
])('accepts one dedicated sibling helper without rewriting label association: %s',source=>{
 const original=source;
 expect(auditTooltips(source,'fixture.tsx')).toEqual([]);
 expect(source).toBe(original);
});
it.each([
 '<div><label>Voice<input/></label><p>Other content</p><HelpTooltip content="Unrelated help."/></div>',
 '<div><label>Voice<input/></label><div><HelpTooltip content="Nearby help."/></div></div>',
 '<div><label>Voice<input/></label><label>Rate<input/></label><HelpTooltip content="Only one helper."/></div>',
 '<div><label>Voice<input/><input/></label><HelpTooltip content="One helper."/></div>',
 '<div><label htmlFor="voice">Voice</label><input id="rate"/><HelpTooltip content="Wrong control."/></div>',
 '<div><label>Voice</label><HelpTooltip content="No control."/></div>',
 '<div><label>Voice<input/></label><Field label="Rate" help="Rate help"/><HelpTooltip content="Voice help."/></div>',
 '<div><label>Voice<input/></label><HelpTooltip content=""/></div>',
 '<div><label>Voice<input/></label><HelpTooltip content={" "}/></div>',
 '<div><label>Voice<input/></label><HelpTooltip content={null}/></div>',
 '<div><label>Voice<input/></label><HelpTooltip content={false}/></div>',
 '<div><label>Voice<input/></label><HelpTooltip content={` `}/></div>',
])('rejects ambiguous, unrelated or empty sibling help: %s',source=>{
 expect(auditTooltips(source,'fixture.tsx').some((failure:{kind:string})=>failure.kind==='label')).toBe(true);
});
it('does not share a sibling tooltip between two labels',()=>{
 expect(auditTooltips('<div><label>Voice<input/></label><label>Rate<input/></label><HelpTooltip content="Help"/></div>','fixture.tsx')).toHaveLength(2);
});

it('accepts only an isolated ID-bound caption wrapper beside its single control',()=>{
 expect(auditTooltips('<div><div><label htmlFor={fieldId}>Voice</label><HelpTooltip content="Voice help"/></div><TextInput id={fieldId} aria-label="Voice"/></div>','fixture.tsx')).toEqual([]);
 expect(auditTooltips('<div><div><label htmlFor="voice">Voice</label><HelpTooltip content="Help"/></div><TextInput id="other"/></div>','fixture.tsx')).toHaveLength(1);
 expect(auditTooltips('<div><div><label htmlFor="voice">Voice</label><HelpTooltip content="Help"/></div><TextInput id="voice"/><TextInput id="other"/></div>','fixture.tsx')).toHaveLength(1);
 expect(auditTooltips('<div><div><label htmlFor="voice">Voice</label><p>Other content</p><HelpTooltip content="Help"/></div><TextInput id="voice"/></div>','fixture.tsx')).toHaveLength(1);
});

it.each([
 ['undefined', 'undefined'],
 ['parenthesized undefined', '(undefined)'],
 ['empty string', "''"],
 ['whitespace string', "'   '"],
 ['empty template', '``'],
 ['whitespace template', '`   `'],
 ['empty concatenation', "'' + ''"],
 ['whitespace concatenation', "' ' + '' + '  '"],
 ['parenthesized concatenation', "('' + (' ' + ''))"],
])('rejects %s help at every supported field boundary', (_description, expression) => {
 expect(auditTooltips(`<label>Voice<HelpTooltip content={${expression}}/><input/></label>`, 'fixture.tsx')).toHaveLength(1);
 expect(auditTooltips(`<Field label="Voice" help={${expression}}><input/></Field>`, 'fixture.tsx')).toHaveLength(1);
 expect(auditTooltips(`<FormField label="Voice" help={${expression}}><input/></FormField>`, 'fixture.tsx')).toHaveLength(1);
 expect(auditTooltips(`<div><label>Voice<input/></label><HelpTooltip content={${expression}}/></div>`, 'fixture.tsx')).toHaveLength(1);
});
it('rejects a tooltip without a content value', () => {
 expect(auditTooltips('<label>Voice<HelpTooltip/><input/></label>', 'fixture.tsx')).toHaveLength(1);
 expect(auditTooltips('<div><label>Voice<input/></label><HelpTooltip/></div>', 'fixture.tsx')).toHaveLength(1);
 expect(auditTooltips('<Field label="Voice" help><input/></Field>', 'fixture.tsx')).toHaveLength(1);
});
it.each([
 '<label>Voice<HelpTooltip content={voiceHelp}/><input/></label>',
 '<Field label="Voice" help={getHelp(field)}><input/></Field>',
 '<label>Voice<HelpTooltip content={prefix + " voice"}/><input/></label>',
 '<FormField label="Voice" help={"Select " + "the voice."}><input/></FormField>',
 '<div><label>Voice<input/></label><HelpTooltip content={dynamicHelp}/></div>',
])('preserves meaningful static and legitimate dynamic help: %s', source => {
 expect(auditTooltips(source, 'fixture.tsx')).toEqual([]);
});
