import {
    Activity,
    BookOpen,
    AlertTriangle,
    ArrowUpCircle,
    Brain,
    CalendarClock,
    Code,
    Coffee,
    Container,
    ExternalLink,
    FileText,
    Globe,
    HardDrive,
    Heart,
    HelpCircle,
    History,
    LayoutDashboard,
    Phone,
    Plug,
    Radio,
    Server,
    Sliders,
    Terminal,
    Users,
    Workflow,
    Wrench,
    Zap,
    type LucideIcon,
} from 'lucide-react';
import { KOFI_URL, SPONSORS_URL } from '../../config/donation';

export type NavAccess = { isAdmin: boolean; capabilities: readonly string[] };
export interface NavItem {
    label: string;
    path: string;
    icon: LucideIcon;
    required: 'admin' | 'public' | 'calls.read' | 'config.read';
    external?: boolean;
    ariaLabel?: string;
    keywords?: string[];
    section?: string;
}
export interface NavGroup {
    title: string;
    collapsible: boolean;
    items: NavItem[];
}
export const topologyPage: NavItem = {
    label: 'Live System Topology', path: '/?view=topology', icon: Activity, required: 'config.read',
    keywords: ['CPU', 'memory', 'disk', 'ARI', 'directories'],
};

export const NAV: NavGroup[] = [
    {
        title: 'Overview',
        collapsible: false,
        items: [
            { label: 'Home', path: '/', icon: LayoutDashboard, required: 'config.read' },
            {
                label: 'Call History',
                path: '/history',
                icon: Phone,
                required: 'calls.read',
                keywords: ['calls', 'phone'],
            },
            {
                label: 'Call Scheduling',
                path: '/scheduling',
                icon: CalendarClock,
                required: 'admin',
                keywords: ['schedule', 'calendar'],
            },
            {
                label: 'Setup Wizard',
                path: '/wizard',
                icon: Zap,
                required: 'admin',
                keywords: ['setup', 'onboard'],
            },
        ],
    },
    {
        title: 'Core Configuration',
        collapsible: false,
        items: [
            { label: 'Agents', path: '/agents', icon: Users, required: 'config.read' },
            { label: 'Knowledge', path: '/knowledge', icon: BookOpen, required: 'config.read' },
            {
                label: 'Providers',
                path: '/providers',
                icon: Server,
                required: 'config.read',
                keywords: ['api', 'openai', 'google'],
            },
            { label: 'Pipelines', path: '/pipelines', icon: Workflow, required: 'admin', keywords: ['flow'] },
            {
                label: 'Audio Profiles',
                path: '/profiles',
                icon: Sliders,
                required: 'admin',
                keywords: ['audio', 'voice'],
            },
            { label: 'Tools', path: '/tools', icon: Wrench, required: 'admin', keywords: ['function'] },
            { label: 'AVA Bot', path: '/ava-bot', icon: Radio, required: 'admin', keywords: ['chat', 'telegram'] },
            { label: 'MCP', path: '/mcp', icon: Plug, required: 'admin', keywords: ['model context'] },
        ],
    },
    {
        title: 'Advanced Settings',
        collapsible: true,
        items: [
            {
                label: 'Voice Activity Detection',
                path: '/vad',
                icon: Activity,
                required: 'admin',
                keywords: ['vad', 'silence'],
            },
            {
                label: 'Streaming',
                path: '/streaming',
                icon: Zap,
                required: 'admin',
                keywords: ['stream', 'real-time'],
            },
            {
                label: 'LLM Defaults',
                path: '/llm',
                icon: Brain,
                required: 'admin',
                keywords: ['model', 'temperature'],
            },
            {
                label: 'Audio Transport',
                path: '/transport',
                icon: Radio,
                required: 'admin',
                keywords: ['rtp', 'codec'],
            },
            {
                label: 'Barge-in',
                path: '/barge-in',
                icon: AlertTriangle,
                required: 'admin',
                keywords: ['interrupt'],
            },
        ],
    },
    {
        title: 'System',
        collapsible: true,
        items: [
            {
                label: 'Environment',
                path: '/env',
                icon: Globe,
                required: 'admin',
                keywords: ['env', 'variables', 'config'],
            },
            {
                label: 'Docker Services',
                path: '/docker',
                icon: Container,
                required: 'admin',
                keywords: ['container', 'service'],
            },
            {
                label: 'Asterisk',
                path: '/asterisk',
                icon: Phone,
                required: 'config.read',
                keywords: ['pbx', 'sip'],
            },
            {
                label: 'Models',
                path: '/models',
                icon: HardDrive,
                required: 'admin',
                keywords: ['download', 'local'],
            },
            {
                label: 'Updates',
                path: '/updates',
                icon: ArrowUpCircle,
                required: 'admin',
                keywords: ['upgrade', 'version'],
            },
            { label: 'Logs', path: '/logs', icon: FileText, required: 'admin', keywords: ['log', 'debug'] },
            { label: 'Users & Roles', path: '/users', icon: Users, required: 'admin' },
            { label: 'Change History', path: '/changes', icon: History, required: 'config.read' },
        ],
    },
    {
        title: 'Developer',
        collapsible: true,
        items: [
            {
                label: 'Terminal',
                path: '/terminal',
                icon: Terminal,
                required: 'admin',
                keywords: ['shell', 'console'],
            },
            {
                label: 'Raw YAML',
                path: '/yaml',
                icon: Code,
                required: 'admin',
                keywords: ['config', 'edit'],
                section: 'Danger Zone',
            },
        ],
    },
    {
        title: 'Support',
        collapsible: false,
        items: [
            { label: 'Help', path: '/help', icon: HelpCircle, required: 'admin', keywords: ['docs', 'faq'] },
            { label: 'API Docs', path: '/docs', icon: ExternalLink, required: 'public', external: true },
            {
                label: 'Support on Ko-fi',
                path: KOFI_URL,
                icon: Coffee,
                required: 'public',
                external: true,
                ariaLabel: 'Support AVA on Ko-fi',
            },
            {
                label: 'Sponsor',
                path: SPONSORS_URL,
                icon: Heart,
                required: 'public',
                external: true,
                ariaLabel: 'Sponsor AVA on GitHub',
            },
        ],
    },
];

export function visibleItem(item: NavItem, access: NavAccess) {
    if (item.required === 'admin') return access.isAdmin;
    return access.isAdmin || item.required === 'public' || access.capabilities.includes(item.required);
}
