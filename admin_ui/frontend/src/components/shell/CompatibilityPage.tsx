import { Suspense, lazy } from 'react';
import { Navigate, parsePath, useLocation } from 'react-router-dom';
const Models = lazy(() => import('../../pages/System/ModelsPage'));

export function LegacySettingsRedirect({ to }: { to: string }) {
    const location = useLocation();
    const destination = parsePath(to);
    const params = new URLSearchParams(location.search);
    for (const [key, value] of new URLSearchParams(destination.search)) {
        if (!params.has(key)) params.append(key, value);
    }
    const search = params.toString();
    return <Navigate to={{ pathname: destination.pathname, search: search ? `?${search}` : '', hash: location.hash || destination.hash }} replace />;
}

export function CompatibilityPage({ page: _page }: { page: 'models' }) {
    return <Suspense fallback={<p role="status">Loading settings…</p>}><Models /></Suspense>;
}
