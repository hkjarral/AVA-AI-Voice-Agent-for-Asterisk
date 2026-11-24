// @vitest-environment jsdom
import { render } from '@testing-library/react';
import { axe } from 'vitest-axe';
import { expect, it } from 'vitest';
import { Button, Card, DataTable, Field, PageHeader, Pill, Select, Skeleton, Sparkline, StatTile, Tabs, TextArea, TextInput, Toggle } from './index';

it.each(['light', 'dark'])('passes axe in the %s theme', async theme => {
    const { container } = render(<main className={theme}>
        <PageHeader title="Overview" actions={<Button>Edit</Button>} />
        <Card title="Activity"><Pill tone="success">Ready</Pill><StatTile label="Calls" value={5} trend={[2, 5]} /></Card>
        <Tabs label="Settings" tabs={[{id:'details', label:'Details'}]} value="details" onChange={() => {}}>
            <Field label="Name"><TextInput /></Field><Field label="Notes"><TextArea /></Field>
            <Field label="Model"><Select><option>Local</option></Select></Field>
            <Field label="Enabled"><Toggle defaultChecked /></Field>
        </Tabs>
        <DataTable columns={[{key:'name',header:'Name'}]} rows={[{name:'Support'}]} empty="No agents" />
        <Sparkline values={[3, 2]} label="Three then two calls" /><Skeleton />
    </main>);
    // jsdom has no layout or computed pixels. The token tests check WCAG contrast.
    expect((await axe(container, {rules:{'color-contrast':{enabled:false}}})).violations).toEqual([]);
});
