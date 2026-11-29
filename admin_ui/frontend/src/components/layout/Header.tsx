import React from 'react';
import { useLocation } from 'react-router-dom';
import { ChevronRight, Sun, Moon, Monitor, Menu } from 'lucide-react';
import { useTheme } from '../../hooks/useTheme';

import { useAuth } from '../../auth/AuthContext';
import { openAskAva } from '../assistant/AskAvaDrawer';
import { NotificationsBell } from './NotificationsBell';

const Header = ({onOpenNavigation, navigationOpen}: {onOpenNavigation?: () => void; navigationOpen?: boolean} = {}) => {
    const {capabilities,isAdmin} = useAuth();
    const location = useLocation();
    const { theme, cycleTheme } = useTheme();
    const pathSegments = location.pathname.split('/').filter(Boolean);

    const getBreadcrumbName = (segment: string) => {
        const map: Record<string, string> = {
            'users': 'Users & Roles',
            'changes': 'Change History',
            'providers': 'Providers',
            'pipelines': 'Pipelines',
            'contexts': 'Agents',
            'tools': 'Tools',
            'vad': 'Voice Activity Detection',
            'streaming': 'Streaming',
            'llm': 'LLM Defaults',
            'env': 'Environment',
            'docker': 'Docker Services',
            'logs': 'System Logs',
            'yaml': 'Raw Configuration'
        };
        return map[segment] || segment.charAt(0).toUpperCase() + segment.slice(1);
    };

    return (
        <header className="h-14 border-b border-border bg-background/95 backdrop-blur supports-[backdrop-filter]:bg-background/60 flex items-center justify-between gap-2 px-2 sm:px-6 z-10 sticky top-0">
            <div className="flex min-w-0 items-center gap-1 overflow-hidden text-sm text-muted-foreground">
                {onOpenNavigation && <button type="button" aria-label="Open navigation" aria-expanded={navigationOpen} onClick={onOpenNavigation} className="shrink-0 rounded p-2 hover:bg-accent"><Menu size={20}/></button>}
                <span className="font-medium text-foreground">{isAdmin ? 'Admin' : 'AVA'}</span>
                {pathSegments.length > 0 && <ChevronRight className="w-4 h-4" />}
                {pathSegments.map((segment, index) => (
                    <React.Fragment key={segment}>
                        <span className={index === pathSegments.length - 1 ? 'font-medium text-foreground' : ''}>
                            {getBreadcrumbName(segment)}
                        </span>
                        {index < pathSegments.length - 1 && <ChevronRight className="w-4 h-4" />}
                    </React.Fragment>
                ))}
            </div>

            <div className="flex items-center gap-2">
                <NotificationsBell serverNotices={capabilities.includes('config.read')}/>
                {capabilities.includes('calls.read') && <button onClick={() => openAskAva()} className="rounded-md border px-3 py-2 text-sm font-medium hover:bg-accent">Ask AVA</button>}
                <button
                    type="button"
                    onClick={cycleTheme}
                    className="p-2 rounded-md hover:bg-accent hover:text-accent-foreground transition-colors"
                    title={`Theme: ${theme} (click to cycle)`}
                    aria-label={`Current theme: ${theme}. Activate to cycle theme`}
                >
                    {theme === 'light' && <Sun className="w-4 h-4" />}
                    {theme === 'dark' && <Moon className="w-4 h-4" />}
                    {theme === 'system' && <Monitor className="w-4 h-4" />}
                </button>
            </div>
        </header>
    );
};

export default Header;
