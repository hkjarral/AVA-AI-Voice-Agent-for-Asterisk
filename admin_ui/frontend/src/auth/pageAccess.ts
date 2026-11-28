import { NAV, visibleItem, type NavAccess } from '../components/layout/nav';

const pages = new Map(NAV.flatMap(group => group.items.filter(item => !item.external).map(item => [item.path, item] as const)));

export function canVisitPage(path: string, access: NavAccess): boolean {
    if (access.isAdmin || path.replace(/\/+$/, '') === '/my-chat') return true;
    if (['/asterisk', '/setup'].includes(path.replace(/\/+$/, ''))) return access.capabilities.includes('config.read');
    const item = pages.get(path.toLowerCase().replace(/\/+$/, '') || '/');
    return Boolean(item && visibleItem(item, access));
}
