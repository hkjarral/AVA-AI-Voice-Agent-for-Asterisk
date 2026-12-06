import {UpgradeFirstStart} from './UpgradeFirstStart';
import { useEffect, useState, useSyncExternalStore, type ReactNode } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { setNotifyNavigator } from '../ui/notify';
import { Modal } from '../ui/Modal';
import Sidebar, { rememberNavigationDefaults } from './Sidebar';
import Header from './Header';
import CommandPalette from '../CommandPalette';

import { useAuth } from '../../auth/AuthContext';
import AskAvaDrawer from '../assistant/AskAvaDrawer';

const compact = '(max-width: 767px)';
function subscribeViewport(notify: () => void) {
    const query = window.matchMedia?.(compact);
    query?.addEventListener('change', notify);
    return () => query?.removeEventListener('change', notify);
}
const isCompact = () => window.matchMedia?.(compact).matches ?? false;
const AppShell = ({ children }: { children: ReactNode }) => {
    const { user, capabilities, hadExistingSession, hadNavigationPreferences } = useAuth();
    useEffect(() => {
        rememberNavigationDefaults(hadExistingSession || hadNavigationPreferences);
    }, [hadExistingSession, hadNavigationPreferences]);
    const mobile = useSyncExternalStore(subscribeViewport, isCompact, () => false);
    const [menu, setMenu] = useState(false);
    const { key } = useLocation();
    const navigate = useNavigate();
    useEffect(() => {
        setNotifyNavigator(to => void navigate(to));
        return () => setNotifyNavigator(null);
    }, [navigate]);
    useEffect(() => {
        setMenu(false);
    }, [key, mobile]);
    return (
        <div className="flex h-screen bg-background text-foreground font-sans overflow-hidden">
            <a
                href="#main-content"
                className="sr-only focus:not-sr-only focus:absolute focus:z-[100] focus:top-2 focus:left-2 focus:rounded-md focus:bg-card focus:px-4 focus:py-2 focus:text-sm focus:font-medium focus:shadow-lg focus:ring-2 focus:ring-ring"
            >
                Skip to main content
            </a>
            {capabilities.includes('calls.read') && <AskAvaDrawer key={user?.username} canApprove={user?.role==='admin' && capabilities.includes('config.approve')} />}
            <CommandPalette />
            {mobile ? (
                <Modal isOpen={menu} onClose={() => setMenu(false)} title="Navigation" drawer>
                    <Sidebar mobile onNavigate={() => setMenu(false)} />
                </Modal>
            ) : (
                <Sidebar />
            )}

            <main className="flex-1 flex flex-col min-w-0">
                <Header onOpenNavigation={mobile ? () => setMenu(true) : undefined} navigationOpen={menu} />

                <div
                    id="main-content"
                    tabIndex={-1}
                    className="flex-1 overflow-auto p-3 sm:p-6 focus:outline-none"
                >
                    <div className="mx-auto w-full max-w-[1800px]">{user?.role === 'admin' && <UpgradeFirstStart key={user.username} />}{children}</div>
                </div>
            </main>
        </div>
    );
};

export default AppShell;
