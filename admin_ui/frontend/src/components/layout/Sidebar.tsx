import { useState, useEffect, Fragment } from 'react';
import { NavLink, useLocation } from 'react-router-dom';
import { ChevronDown, ChevronsLeft, ChevronsRight, MessageCircle, Lock, LogOut, Search } from 'lucide-react';
import { loadProvidersPage } from '../../pages/loadProvidersPage';
import { useAuth } from '../../auth/AuthContext';
import { useSidebarCollapsed } from '../../hooks/useSidebarCollapsed';
import ChangePasswordModal from '../auth/ChangePasswordModal';
import { NAV, visibleItem } from './nav';
import { openCommandPalette } from '../CommandPalette';

export const GROUP_KEY = 'ava.nav.collapsed';
const defaults = NAV.filter(group => group.collapsible).map(group => group.title);
function loadGroups(existing: boolean): string[] {
    try {
        const saved = localStorage.getItem(GROUP_KEY);
        if (saved) {
            const parsed: unknown = JSON.parse(saved);
            if (Array.isArray(parsed)) return defaults.filter(name => parsed.includes(name));
        }
    } catch {
        /* Use in-memory preferences when storage is unavailable. */
    }
    return existing ? [] : defaults;
}
export function rememberNavigationDefaults(existing: boolean) {
    try {
        if (localStorage.getItem(GROUP_KEY) === null)
            localStorage.setItem(GROUP_KEY, JSON.stringify(loadGroups(existing)));
    } catch {
        /* Navigation also works without browser storage. */
    }
}
const itemClasses = (collapsed: boolean, active: boolean) =>
    `flex items-center ${collapsed ? 'justify-center' : 'gap-3'} px-3 py-2 rounded-md text-sm font-medium ${
        active ? 'bg-primary/10 text-primary' : 'text-muted-foreground hover:bg-accent hover:text-foreground'
    }`;
const preloadProviders = () => {
    void loadProvidersPage().catch(() => {});
};

const CollapseToggle = ({ collapsed, onToggle }: { collapsed: boolean; onToggle: () => void }) => {
    const label = collapsed ? 'Expand sidebar' : 'Collapse sidebar';
    return (
        <button
            type="button"
            onClick={onToggle}
            aria-label={label}
            aria-expanded={!collapsed}
            title={label}
            className="p-2 rounded-md text-muted-foreground hover:bg-accent hover:text-foreground transition-colors"
        >
            {collapsed ? <ChevronsRight className="w-4 h-4" /> : <ChevronsLeft className="w-4 h-4" />}
        </button>
    );
};

const Sidebar = ({ mobile = false, onNavigate }: { mobile?: boolean; onNavigate?: () => void }) => {
    const access = useAuth();
    const { user, logout } = access;
    const { pathname } = useLocation();
    const [isPasswordModalOpen, setIsPasswordModalOpen] = useState(false);
    const rail = useSidebarCollapsed();
    const collapsed = !mobile && rail.collapsed;
    const [closed, setClosed] = useState(() =>
        loadGroups(access.hadExistingSession || access.hadNavigationPreferences)
    );
    // Save the first-install defaults too, so a reload with a valid token preserves them.
    const persist = (names: string[]) => {
        try {
            localStorage.setItem(GROUP_KEY, JSON.stringify(names));
        } catch {
            /* optional storage */
        }
    };
    useEffect(() => {
        persist(closed);
    }, [closed]);
    const toggleGroup = (name: string) =>
        setClosed(old => (old.includes(name) ? old.filter(x => x !== name) : [...old, name]));
    return (
        <aside
            className={`${mobile ? 'w-full' : collapsed ? 'w-16' : 'w-64'} shrink-0 border-r border-border bg-card flex flex-col h-full min-h-0`}
        >
            <div className={`flex items-center ${collapsed ? 'flex-col' : ''} gap-2 p-3 border-b`}>
                <img src="/mascot_transparent.png" alt="AVA Mascot" className="w-10 h-10 object-contain" />
                {!collapsed && (
                    <div className="flex-1">
                        <strong>AVA</strong>
                        <p className="text-xs text-muted-foreground">AI Voice Agent for Asterisk</p>
                    </div>
                )}
                {!mobile && <CollapseToggle collapsed={collapsed} onToggle={rail.toggle} />}
            </div>
            <button
                type="button"
                aria-label="Search or ask AVA"
                title="Search or ask AVA"
                onClick={openCommandPalette}
                className="m-2 flex items-center justify-center gap-2 border rounded-md px-2 py-2 text-sm hover:bg-accent"
            >
                <Search size={16} aria-hidden="true" />
                {!collapsed && (
                    <>
                        Search or ask AVA <kbd className="ml-auto text-xs">⌘K</kbd>
                    </>
                )}
            </button>
            <nav aria-label="Main navigation" className="flex-1 overflow-y-auto px-2 py-3">
                {NAV.map(group => {
                    const items = group.items.filter(item => visibleItem(item, access));
                    if (!items.length) return null;
                    const active = items.some(
                        item =>
                            !item.external &&
                            (pathname === item.path ||
                                (item.path !== '/' && pathname.startsWith(item.path + '/')))
                    );
                    const open = collapsed || active || !closed.includes(group.title);
                    const headingClass =
                        'px-3 mb-1 text-xs font-semibold text-muted-foreground uppercase tracking-wider';
                    return (
                        <section key={group.title} aria-label={group.title} className="mb-4">
                            {!collapsed &&
                                (group.collapsible ? (
                                    <button
                                        type="button"
                                        aria-expanded={open}
                                        aria-disabled={active}
                                        onClick={() => {
                                            if (!active) toggleGroup(group.title);
                                        }}
                                        className={`${headingClass} flex items-center w-full justify-between py-1`}
                                    >
                                        {group.title}
                                        <ChevronDown
                                            aria-hidden="true"
                                            size={14}
                                            className={open ? '' : '-rotate-90'}
                                        />
                                    </button>
                                ) : (
                                    <h3 className={headingClass}>{group.title}</h3>
                                ))}
                            {open &&
                                items.map(item => {
                                    const Icon = item.icon;
                                    const content = (
                                        <>
                                            <Icon className="w-4 h-4 shrink-0" aria-hidden="true" />
                                            {!collapsed && <span>{item.label}</span>}
                                        </>
                                    );
                                    const label = item.ariaLabel ?? (collapsed ? item.label : undefined);
                                    const title = collapsed ? item.label : undefined;
                                    const preload =
                                        item.path === '/providers' && access.isAdmin
                                            ? preloadProviders
                                            : undefined;
                                    return (
                                        <Fragment key={item.path}>
                                            {item.section && !collapsed && (
                                                <h4 className={headingClass}>{item.section}</h4>
                                            )}
                                            {item.external ? (
                                                <a
                                                    href={item.path}
                                                    target="_blank"
                                                    rel="noopener noreferrer"
                                                    aria-label={label}
                                                    title={title}
                                                    className={itemClasses(collapsed, false)}
                                                >
                                                    {content}
                                                </a>
                                            ) : (
                                                <NavLink
                                                    to={item.path}
                                                    end={item.path === '/'}
                                                    onClick={onNavigate}
                                                    onPointerEnter={preload}
                                                    onFocus={preload}
                                                    aria-label={label}
                                                    title={title}
                                                    className={({ isActive }) =>
                                                        itemClasses(collapsed, isActive)
                                                    }
                                                >
                                                    {content}
                                                </NavLink>
                                            )}
                                        </Fragment>
                                    );
                                })}
                        </section>
                    );
                })}
            </nav>
            <div className="p-4 border-t border-border/50">
                {user?.is_recovery === false && <NavLink to={access.isAdmin ? '/users?tab=chat' : '/my-chat'} title="My chat" aria-label="My chat"
                    className="mb-2 flex items-center gap-2 rounded px-2 py-1 text-sm hover:bg-accent">
                    <MessageCircle className="h-4 w-4" />{!collapsed && 'My chat'}
                </NavLink>}
                <div className={`flex items-center mb-3 ${collapsed ? 'justify-center' : 'gap-3 px-2'}`}>
                    <div className="w-8 h-8 rounded-full bg-accent flex items-center justify-center text-xs font-bold uppercase shrink-0">
                        {user?.username?.substring(0, 2) || 'AD'}
                    </div>
                    {!collapsed && (
                        <div className="flex-1 min-w-0">
                            <p className="text-sm font-medium truncate">{user?.username || 'Admin'}</p>
                            <p className="text-xs text-muted-foreground truncate">
                                {user?.role === 'admin' ? 'Administrator' : 'Viewer'}
                            </p>
                        </div>
                    )}
                </div>
                <div className={`flex gap-2 ${collapsed ? 'flex-col items-center' : ''}`}>
                    <button
                        onClick={() => setIsPasswordModalOpen(true)}
                        className={`${collapsed ? '' : 'flex-1'} flex items-center justify-center gap-2 px-2 py-1.5 text-xs font-medium text-muted-foreground hover:text-foreground hover:bg-accent rounded-md transition-colors`}
                        title="Change Password"
                        aria-label={collapsed ? 'Change Password' : undefined}
                    >
                        <Lock className="w-3 h-3" />
                        {!collapsed && 'Password'}
                    </button>
                    <button
                        onClick={logout}
                        className={`${collapsed ? '' : 'flex-1'} flex items-center justify-center gap-2 px-2 py-1.5 text-xs font-medium text-destructive hover:bg-destructive/10 rounded-md transition-colors`}
                        title="Logout"
                        aria-label={collapsed ? 'Logout' : undefined}
                    >
                        <LogOut className="w-3 h-3" />
                        {!collapsed && 'Logout'}
                    </button>
                </div>
            </div>

            <ChangePasswordModal isOpen={isPasswordModalOpen} onClose={() => setIsPasswordModalOpen(false)} />
        </aside>
    );
};
export default Sidebar;
