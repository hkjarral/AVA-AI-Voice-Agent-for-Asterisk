// @vitest-environment jsdom
import { createRef, useState } from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it, vi } from 'vitest';
import '@testing-library/jest-dom/vitest';
import { Button, Card, DataTable, Field, PageHeader, Pill, Select, Skeleton, Sparkline, StatTile, Tabs, TextArea, TextInput, Toggle } from './index';

it.each(['primary', 'secondary', 'ghost', 'danger'] as const)('renders the %s button without accidental form submission', async variant => {
    const submit = vi.fn(e => e.preventDefault());
    render(<form onSubmit={submit}><Button variant={variant} size="sm">Check</Button></form>);
    await userEvent.click(screen.getByRole('button', { name: 'Check' }));
    expect(submit).not.toHaveBeenCalled();
});

it('suppresses duplicate submissions while a submit button is loading', async () => {
    const submit = vi.fn(e => e.preventDefault());
    render(<form onSubmit={submit}><Button type="submit" loading>Saving</Button></form>);
    const button = screen.getByRole('button', { name: 'Saving' });
    expect(button).toBeDisabled();
    expect(button).toHaveAttribute('aria-busy', 'true');
    await userEvent.dblClick(button);
    expect(submit).not.toHaveBeenCalled();
});

it('forwards native refs, labels, input constraints and described errors through Field', async () => {
    const ref = createRef<HTMLInputElement>();
    const select = createRef<HTMLSelectElement>();
    const area = createRef<HTMLTextAreaElement>();
    render(<>
        <span id="units">seconds</span>
        <Field htmlFor="delay" label="Delay" help="Delay before retry" hint="Use whole numbers" error="Too small">
            <TextInput ref={ref} type="number" min={1} aria-describedby="units" />
        </Field>
        <Field label="Mode"><Select ref={select} defaultValue="on"><option value="on">On</option></Select></Field>
        <Field label="Prompt"><TextArea ref={area} disabled /></Field>
    </>);
    const delay = screen.getByLabelText('Delay');
    expect(ref.current).toBe(delay);
    expect(delay).toHaveAttribute('id', 'delay');
    expect(delay).toHaveAttribute('aria-invalid', 'true');
    expect(delay).toHaveAccessibleDescription('seconds Use whole numbers Too small');
    expect(screen.getByRole('alert')).toHaveTextContent('Too small');
    expect(select.current).toBe(screen.getByLabelText('Mode'));
    expect(area.current).toBeDisabled();
    await userEvent.click(screen.getByRole('button', { name: 'Help for Delay' }));
    expect(screen.getByRole('tooltip')).toHaveTextContent('Delay before retry');
});

it('operates a controlled switch by keyboard and forwards its native ref', async () => {
    const ref = createRef<HTMLInputElement>();
    function Example() {
        const [on, setOn] = useState(false);
        return <Field label="Enabled"><Toggle ref={ref} checked={on} onChange={e => setOn(e.target.checked)} /></Field>;
    }
    render(<Example />);
    await userEvent.tab();
    expect(ref.current).toHaveFocus();
    await userEvent.keyboard(' ');
    expect(screen.getByRole('switch', { name: 'Enabled' })).toBeChecked();
});

it('retains native checkbox appearance and space-key selection for compact checklist items', async () => {
    render(<label><Toggle role="checkbox" className="h-4 w-4" />Include missed calls</label>);
    const check = screen.getByRole('checkbox', { name: 'Include missed calls' });
    expect(check).not.toHaveClass('appearance-none');
    await userEvent.tab();
    await userEvent.keyboard(' ');
    expect(check).toBeChecked();
});

it('moves the active tab and focus with arrows, Home and End', async () => {
    function Example() {
        const [value, setValue] = useState('a');
        return <Tabs label="Views" tabs={[{ id: 'a', label: 'One' }, { id: 'b', label: 'Two' }]} value={value} onChange={setValue}>{value}</Tabs>;
    }
    render(<Example />);
    const [a, b] = screen.getAllByRole('tab');
    await userEvent.tab();
    expect(a).toHaveFocus();
    await userEvent.keyboard('{ArrowLeft}');
    expect(b).toHaveFocus();
    expect(b).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByRole('tabpanel', { name: 'Two' })).toHaveTextContent('b');
    await userEvent.keyboard('{ArrowRight}{End}{Home}');
    expect(a).toHaveFocus();
    expect(b.tabIndex).toBe(-1);
});

it('handles empty/loading data, activates a row with the keyboard, and respects nested actions', async () => {
    const click = vi.fn();
    const columns = [{ key: 'name', header: 'Name' }, { key: 'action', header: 'Action', render: () => <button>Inspect</button> }];
    const row = { name: 'Support' };
    const table = (rows: typeof row[], loading = false) => <DataTable columns={columns} rows={rows} empty="No agents" loading={loading} onRowClick={click} />;
    const { rerender } = render(table([]));
    expect(screen.getByText('No agents')).toBeVisible();
    rerender(table([], true));
    expect(screen.getByRole('status')).toHaveTextContent('Loading');
    rerender(table([row]));
    await userEvent.tab();
    await userEvent.keyboard('{Enter} ');
    expect(click.mock.calls).toEqual([[row], [row]]);
    await userEvent.tab();
    await userEvent.keyboard('{Enter}');
    expect(click).toHaveBeenCalledTimes(2);
});

it('renders headings, optional actions, semantic pill text and accessible trend alternatives', () => {
    render(<>
        <PageHeader title="Providers" eyebrow="Configuration" description="Connections" actions={<Button>Edit</Button>} />
        <Card title="Call activity" description="Last hour" actions={<Button>Details</Button>}>
            <StatTile label="Calls" value={3} hint="Three observations" trend={[1, 2, 3]} />
            {(['success','danger','info','neutral','brand'] as const).map(tone => <Pill key={tone} tone={tone}>{tone}</Pill>)}
            <Sparkline values={[4, 4]} label="Steady at four" /><Skeleton lines={2} />
        </Card>
    </>);
    expect(screen.getByRole('heading', { name: 'Providers', level: 1 })).toBeVisible();
    expect(screen.getByRole('heading', { name: 'Call activity', level: 2 })).toBeVisible();
    expect(screen.getByText('Three observations')).toBeVisible();
    expect(screen.getByText('danger')).toBeVisible();
    expect(screen.getByRole('img', { name: 'Steady at four' })).toBeVisible();
    expect(screen.getByRole('img', {name: /1.*2.*3/})).toBeVisible();
    expect(screen.getByRole('status')).toHaveTextContent('Loading');
});
