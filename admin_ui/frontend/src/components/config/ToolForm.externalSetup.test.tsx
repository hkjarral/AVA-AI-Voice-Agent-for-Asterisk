// @vitest-environment jsdom
import { useState } from 'react';
import { it, expect, vi } from 'vitest';
import { render, screen, fireEvent, within } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { MemoryRouter } from 'react-router-dom';
import ToolForm from './ToolForm';

vi.mock('axios', () => ({
    default: {
        get: vi.fn(() => Promise.reject(new Error('offline fixture'))),
        post: vi.fn(() => Promise.reject(new Error('offline fixture'))),
        isCancel: vi.fn(() => false),
    },
}));


it.each(['send_email_summary','request_transcript'] as const)('guides the selected mail transport on %s',section => {
    const Harness=()=> {
        const [config,setConfig]=useState({[section]:{enabled:true,provider:'smtp'}});
        return <ToolForm section={section} config={config} onChange={setConfig}/>;
    };
    render(<MemoryRouter><Harness/></MemoryRouter>);
    const form=screen.getByRole('combobox',{name:'Email Provider'}).closest('.grid')!;
    const ui=within(form as HTMLElement);
    expect(ui.getByText('Set up SMTP email',{selector:'summary'}).closest('details')?.textContent).toContain('SMTP_TLS_MODE');
    expect(ui.queryByText('Set up Resend email',{selector:'summary'})).toBeNull();
    fireEvent.change(ui.getByLabelText('Email Provider'),{target:{value:'resend'}});
    expect(ui.getByText('Set up Resend email',{selector:'summary'}).closest('details')?.textContent).toContain('Sending access');
    expect(ui.queryByText('Set up SMTP email',{selector:'summary'})).toBeNull();
    fireEvent.change(ui.getByLabelText('Email Provider'),{target:{value:'auto'}});
    expect(ui.getAllByText(/^Set up (SMTP|Resend) email$/,{selector:'summary'})).toHaveLength(2);
});

it.each(['send_email_summary','request_transcript'] as const)('explains the existing engine default and a managed environment selection on %s',section=>{
    const onChange=vi.fn();
    const view=render(<MemoryRouter><ToolForm section={section} config={{[section]:{enabled:true}}} onChange={onChange}/></MemoryRouter>);
    expect(screen.getByRole('combobox',{name:'Email Provider'})).toHaveValue('resend');
    const ref=section==='send_email_summary' ? '${SEND_EMAIL_PROVIDER:-resend}' : '${REQUEST_TRANSCRIPT_PROVIDER:-resend}';
    view.rerender(<MemoryRouter><ToolForm section={section} config={{[section]:{enabled:true,provider:ref}}} onChange={onChange}/></MemoryRouter>);
    const select=screen.getByRole('combobox',{name:'Email Provider'});
    expect(select).toHaveValue(ref);
    expect(within(select.closest('.grid') as HTMLElement).getByText(/selected by the engine environment/i)).toBeVisible();
    expect(onChange).not.toHaveBeenCalled();
});

it.each([
    ['google_calendar','Connect Google Calendar','Calendar ID'],
    ['microsoft_calendar','Connect Microsoft Calendar','Calendars.ReadWrite'],
] as const)('shows the external registration and access check on %s', (section,title,required) => {
    render(<MemoryRouter><ToolForm section={section} config={{[section]:{enabled:true}}} onChange={vi.fn()}/></MemoryRouter>);
    const heading=screen.getByText(title,{selector:'summary'});
    expect(heading).toBeVisible();
    const body=heading.closest('details');
    expect(body?.querySelectorAll('ol > li').length).toBeGreaterThanOrEqual(6);
    expect(body?.textContent).toContain(required);
    expect(body?.textContent).toContain('Verify');
});
