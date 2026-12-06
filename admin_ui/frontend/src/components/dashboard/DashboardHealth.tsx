import { createContext, useContext, type ReactNode } from 'react';
import { useLiveStatus, type LiveStatusState } from '../../hooks/useLiveStatus';

const DashboardHealth = createContext<LiveStatusState | null>(null);

/** One stream/poll lifecycle survives Overview / Topology tab changes. */
export function DashboardHealthProvider({children}: {children: ReactNode}) {
    const health = useLiveStatus();
    return <DashboardHealth.Provider value={health}>{children}</DashboardHealth.Provider>;
}

export function useDashboardHealth(): LiveStatusState {
    const health = useContext(DashboardHealth);
    if (!health) throw new Error('Dashboard health requires DashboardHealthProvider');
    return health;
}
