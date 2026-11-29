// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { render, screen, within } from '@testing-library/react';
import { expect, it } from 'vitest';
import { ConversationQualityCard, conversationQualityCard } from './ConversationQualityCard';
import {CardRow} from '../shell/CardRow';
const figures = [
    { caption: 'Exchanges (median)', value: '3', help: 'Median conversational exchanges.' },
];
it('splits only known hangups and explains unknown older records', () => {
    render(
        <ConversationQualityCard figures={figures} endedBy={{ caller: 1, ava: 3, unknown: 2128 }} />
    );
    expect(screen.getByText('Caller hung up 25%')).toBeVisible();
    expect(screen.getByText('75% AVA hung up')).toBeVisible();
    // No help glyph (R3); the unknown count stays in the bar's accessible name.
    expect(screen.queryByRole('button', { name: 'Who hung up help' })).toBeNull();
    expect(screen.getByRole('img', { name: 'Caller 25%, AVA 75% · 2,128 without a recorded ended-by' })).toBeVisible();
});
it('leaves the split empty when no ended-by sample exists', () => {
    render(
        <ConversationQualityCard figures={figures} endedBy={{ caller: 0, ava: 0, unknown: 5 }} />
    );
    expect(screen.getByText('Who hung up · recorded from 8.0 onward')).toBeVisible();
    expect(screen.getByRole('img', { name: 'No recorded hang-up samples' }).children).toHaveLength(
        0
    );
});
it('distinguishes missing API data from a verified zero-sample split', () => {
    render(<ConversationQualityCard figures={figures} />);
    expect(screen.getByText('Hang-up data unavailable')).toBeVisible();
    expect(screen.queryByText('Who hung up · recorded from 8.0 onward')).toBeNull();
});

const qualityFigures=[
    {caption:'Exchanges (median)',value:'21',help:'Median conversational exchanges.'},
    {caption:'Median latency',value:'0.42 s',help:'Median observed reply latency.'},
    {caption:'Interruptions (barge-ins)',value:'2',help:'Median interruptions per call.'},
];
it.each([{name:'History four-up',width:370.75},{name:'Dashboard',width:374.5}])('keeps all three figures in a fixed column row at the $name card width',({width})=>{
    render(<div style={{width:width*4+48}}><CardRow cards={[
        ...[1,2].map(id=>({id:String(id),label:`Other ${id}`,help:'Existing card.',figures:[]})),
        conversationQualityCard({figures:qualityFigures,endedBy:{caller:1,ava:2,unknown:0}}),
        {id:'last',label:'Last',help:'Existing card.',figures:[]},
    ]}/></div>);
    const quality=within(screen.getByRole('region',{name:'Conversation quality'}));
    const cells=qualityFigures.map(figure=>quality.getByText(figure.value).parentElement!);
    const row=cells[0].parentElement!;
    expect(row).toHaveClass('grid','grid-cols-3');
    expect(row).not.toHaveClass('flex-wrap');
    expect(Array.from(row.children)).toEqual(cells);
    for(const figure of qualityFigures){
        expect(quality.getByText(figure.value)).toHaveClass('text-xl','tabular-nums');
        expect(quality.getByText(figure.caption)).toHaveClass('min-w-0','break-words');
    }
});
it('balances the existing two Dashboard figures without an empty third column',()=>{
    render(<ConversationQualityCard figures={qualityFigures.slice(0,2)}/>);
    const row=screen.getByText('21').parentElement!.parentElement!;
    expect(row).toHaveClass('grid','grid-cols-2');expect(row.children).toHaveLength(2);
    expect(row).not.toHaveClass('grid-cols-3');
});
it('retains the existing flex-wrap and value size for unrelated cards',()=>{
    render(<CardRow cards={[{id:'ordinary',label:'Ordinary',help:'Existing card.',figures:qualityFigures}]}/>);
    const value=screen.getByText('21');
    expect(value).toHaveClass('text-2xl','tabular-nums');
    expect(value.parentElement!.parentElement!).toHaveClass('flex','flex-wrap','gap-4');
});
