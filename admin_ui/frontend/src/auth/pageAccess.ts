type PageAccess = { isAdmin: boolean; capabilities: readonly string[] };

export function canVisitPage(path: string, access: PageAccess): boolean {
    if (access.isAdmin) return true;
    switch (path.toLowerCase().replace(/\/+$/, '') || '/') {
        case '/history':
            return access.capabilities.includes('calls.read');
        case '/':
        case '/agents':
        case '/providers':
        case '/changes':
            return access.capabilities.includes('config.read');
        default:
            return false;
    }
}
