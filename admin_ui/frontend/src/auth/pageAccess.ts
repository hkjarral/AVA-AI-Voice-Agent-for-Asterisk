import { NAV, visibleItem, type NavAccess } from '../components/layout/nav';

const pages = new Map(NAV.flatMap(group => group.items.filter(item => !item.external).map(item => [item.path, item] as const)));

export function canVisitPage(path: string, access: NavAccess): boolean {
    const clean = path.replace(/\/+$/, '');
    if (clean === '/my-chat') return true;
    if (['/asterisk', '/setup'].includes(clean)) return access.isAdmin || access.capabilities.includes('config.read');
    const item = pages.get(clean.toLowerCase() || '/');
    return item ? visibleItem(item, access) : access.isAdmin;
}
