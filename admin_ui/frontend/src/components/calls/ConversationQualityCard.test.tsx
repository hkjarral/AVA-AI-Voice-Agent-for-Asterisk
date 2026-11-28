// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { expect, it } from 'vitest';
import { ConversationQualityCard } from './ConversationQualityCard';
const figures = [
    { caption: 'Exchanges (median)', value: '3', help: 'Median conversational exchanges.' },
];
it('splits only known hangups and explains unknown older records', () => {
    render(
        <ConversationQualityCard figures={figures} endedBy={{ caller: 1, ava: 3, unknown: 2128 }} />
    );
    expect(screen.getByText('Caller hung up 25%')).toBeVisible();
    expect(screen.getByText('75% AVA hung up')).toBeVisible();
    fireEvent.focus(screen.getByRole('button', { name: 'Who hung up help' }));
    expect(screen.getByRole('tooltip')).toHaveTextContent(
        'Unknown: 2,128 calls recorded before 8.0'
    );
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
