// @vitest-environment jsdom
import {render, screen} from '@testing-library/react';
import {expect, it, vi} from 'vitest';
import {DashboardHealthProvider, useDashboardHealth} from './DashboardHealth';
import {useLiveStatus} from '../../hooks/useLiveStatus';

vi.mock('../../hooks/useLiveStatus', () => ({useLiveStatus: vi.fn(() => ({
    snapshot: null, loading: true, connected: false, mode: 'idle', error: null, isStale: true,
}))}));

it('shares one health owner among dashboard consumers', () => {
    function Consumer({name}: {name: string}) {
        return <span>{name}: {useDashboardHealth().isStale ? 'unavailable' : 'live'}</span>;
    }
    const {unmount} = render(<DashboardHealthProvider>
        <Consumer name="Overview"/><Consumer name="Topology"/>
    </DashboardHealthProvider>);
    expect(useLiveStatus).toHaveBeenCalledTimes(1);
    expect(screen.getByText('Overview: unavailable')).toBeTruthy();
    expect(screen.getByText('Topology: unavailable')).toBeTruthy();
    unmount();
});
