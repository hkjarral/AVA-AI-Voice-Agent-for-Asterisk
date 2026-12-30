import { HashScroll } from './components/shell/HashScroll';
import { CompatibilityPage, LegacySettingsRedirect } from './components/shell/CompatibilityPage';
import React, { useEffect, useRef, useState, Suspense, lazy } from 'react';
import { createBrowserRouter, RouterProvider, Routes, Route, Navigate, useNavigate, useLocation } from 'react-router-dom';
import { Toaster } from 'sonner';
import { ConfirmDialogProvider } from './hooks/useConfirmDialog';
import AppShell from './components/layout/AppShell';
import { RoutedPageBoundary } from './components/layout/RoutedPageBoundary';
import QuerySessionBoundary from './components/QuerySessionBoundary';
import SettingsNavigationGuard from './components/SettingsNavigationGuard';
import {Skeleton} from './components/ui/Skeleton';
import ErrorPanel from './components/ui/ErrorPanel';
import axios from 'axios';
import { loadProvidersPage } from './pages/loadProvidersPage';

// Auth
import { canVisitPage } from './auth/pageAccess';
import ViewerOverview from './pages/ViewerOverview';
import { AuthProvider, useAuth } from './auth/AuthContext';
import { RequireAuth } from './auth/RequireAuth';

const Dashboard = lazy(() => import('./pages/Dashboard'));
const CallRecordingPage = lazy(() => import("./pages/CallRecordingPage").then(m => ({ default: m.CallRecordingPage })));
const CallHistoryPage = lazy(() => import('./pages/CallHistoryPage'));
const CallSchedulingPage = lazy(() => import('./pages/CallSchedulingPage'));
const LoginPage = lazy(() => import('./pages/LoginPage'));
const ProvidersPage = lazy(loadProvidersPage);
const PipelinesPage = lazy(() => import('./pages/PipelinesPage'));
const ToolsPage = lazy(() => import('./pages/ToolsPage'));
const KnowledgePage = lazy(() => import('./pages/KnowledgePage'));
const AgentsPage = lazy(() => import('./pages/AgentsPage'));
const AgentBuildPage = lazy(() => import('./pages/AgentBuildPage'));
const AgentEditorPage = lazy(() => import('./pages/AgentEditorPage'));
const MigrationStatusPage = lazy(() => import('./pages/MigrationStatusPage'));
const LegacyContextsRedirect = lazy(() => import('./pages/LegacyContextsRedirect'));
const ProfilesPage = lazy(() => import('./pages/ProfilesPage'));
const AvaBotPage = lazy(() => import('./pages/AvaBotPage'));
const VADPage = lazy(() => import('./pages/Advanced/VADPage'));
const StreamingPage = lazy(() => import('./pages/Advanced/StreamingPage'));
const TransportPage = lazy(() => import('./pages/Advanced/TransportPage'));
const ChangeHistoryPage = lazy(() => import('./pages/System/ChangeHistoryPage'));
const ReportsPanel = lazy(() => import('./components/avabot/ReportsPanel'));
const MyChatPanel = lazy(() => import('./components/account/MyChatPanel'));
const UsersPage = lazy(() => import('./pages/System/UsersPage'));
const EnvPage = lazy(() => import('./pages/System/EnvPage'));
const DockerPage = lazy(() => import('./pages/System/DockerPage'));
const HelpPage = lazy(() => import('./pages/HelpPage'));
const ApiDocsPage = lazy(() => import('./pages/ApiDocsPage'));
const Wizard = lazy(() => import('./pages/Wizard'));
const RawYamlPage = lazy(() => import('./pages/Advanced/RawYamlPage'));
const LogsPage = lazy(() => import('./pages/System/LogsPage'));
const TerminalPage = lazy(() => import('./pages/System/TerminalPage'));
const UpdatesPage = lazy(() => import('./pages/System/UpdatesPage'));
const SetupPage = lazy(() => import('./pages/SetupPage'));

// Loading fallback for lazy-loaded pages
const PageLoader = () => <div aria-label="Loading page" className="min-h-32 py-4"><Skeleton lines={4}/></div>;

// Auth/Setup Guard
export const SetupGuard = ({ children }: { children: React.ReactNode }) => {
    const [loading, setLoading] = useState(true);
    const [redirectingToWizard, setRedirectingToWizard] = useState(false);
    const [error, setError] = useState<{ kind: 'http' | 'transport'; message: string } | null>(null);
    const [retryCount, setRetryCount] = useState(0);
    const navigate = useNavigate();
    const location = useLocation();
    const initialPath = useRef(location.pathname);
    const navigateRef = useRef(navigate);
    const locationPathRef = useRef(location.pathname);
    navigateRef.current = navigate;
    locationPathRef.current = location.pathname;
    useEffect(() => {
        if (location.pathname === '/wizard') setRedirectingToWizard(false);
    }, [location.pathname]);

    useEffect(() => {
        let mounted = true;
        let activeController: AbortController | null = null;
        let retryTimer: ReturnType<typeof setTimeout> | null = null;

        const checkStatus = async (attempt = 0) => {
            activeController = new AbortController();
            const timeoutId = setTimeout(() => activeController?.abort(), 5000);
            try {
                const res = await axios.get('/api/wizard/status', {
                    signal: activeController.signal
                });

                if (mounted) {
                    // Apply the setup decision to the entry URL, including bookmarks. A slow response
                    // must not take the operator away from a page they have since opened.
                    if ((!res.data.configured || res.data.resume_required) && locationPathRef.current === initialPath.current && locationPathRef.current !== '/wizard') {
                        setRedirectingToWizard(true);
                        navigateRef.current('/wizard');
                    }
                    setError(null);
                    setLoading(false);
                }
            } catch (err) {
                if (!mounted) return;
                console.error('Failed to check setup status', err);

                // A single delayed probe should not replace the entire UI with a
                // persistent outage screen. Retry once after a short pause.
                if (attempt === 0) {
                    retryTimer = setTimeout(() => checkStatus(1), 500);
                    return;
                }

                const status = axios.isAxiosError(err) ? err.response?.status : undefined;
                const timedOut = axios.isAxiosError(err) && err.code === 'ERR_CANCELED';
                setError({
                    kind: status ? 'http' : 'transport',
                    message: status
                        ? `The backend API returned HTTP ${status} while checking setup status.`
                        : timedOut
                            ? 'The backend API did not respond before the setup check timed out.'
                            : 'Could not reach the backend API.',
                });
                setLoading(false);
            } finally {
                clearTimeout(timeoutId);
            }
        };

        setLoading(true);
        setError(null);
        checkStatus();

        return () => {
            mounted = false;
            activeController?.abort();
            if (retryTimer) clearTimeout(retryTimer);
        };
    }, [retryCount]);

    const Frame = location.pathname === '/wizard' ? React.Fragment : AppShell;

    // The initial page waits for its setup decision. Explicit operator navigation
    // can still open a different page while that request is slow or unavailable.
    const initialPage = location.pathname === initialPath.current;
    if (initialPage && (loading || (redirectingToWizard && location.pathname !== '/wizard'))) {
        return <Frame><PageLoader/></Frame>;
    }

    if (error && initialPage) {
        const isHttpError = error.kind === 'http';
        console.warn("SetupGuard: setup status check failed:", error.message);
        return (
            <Frame><div className="min-h-[400px] flex items-center justify-center flex-col gap-4 px-6 text-center">
                <ErrorPanel title={isHttpError ? 'Setup status check failed' : 'Backend unavailable'}
                    message={isHttpError
                        ? `${error.message} Check the Admin UI service logs and permissions, then retry.`
                        : `${error.message} Check that the service is up and reachable, then retry.`}/>
                <button
                    onClick={() => setRetryCount((c) => c + 1)}
                    className="px-4 py-2 text-sm font-medium bg-primary text-primary-foreground rounded-md hover:bg-primary/90"
                >
                    Retry
                </button>
            </div></Frame>
        );
    }

    return <Frame>{children}</Frame>;
};

function AccessFrame({ children }: { children: React.ReactNode }) {
    const access = useAuth();
    const { pathname } = useLocation();
    if (!canVisitPage(pathname, access)) return <AppShell><h1>You don't have access to this page</h1></AppShell>;
    return access.isAdmin ? <SetupGuard>{children}</SetupGuard> : <AppShell>{children}</AppShell>;
}

export function ApplicationRoutes() {
    const { isAdmin, capabilities, user, apiDocsEnabled } = useAuth();
    return (
        <QuerySessionBoundary><SettingsNavigationGuard/><Routes>
            <Route path="/login" element={<Suspense fallback={<PageLoader />}><LoginPage /></Suspense>} />

            <Route path="/call-recording" element={<RequireAuth><Suspense fallback={<PageLoader />}><CallRecordingPage /></Suspense></RequireAuth>} />
            <Route path="*" element={
                <RequireAuth>
                    <AccessFrame>
                        <RoutedPageBoundary><Suspense fallback={<PageLoader />}><HashScroll/>
                            <Routes>
                                {/* Setup Wizard Route (lazy) */}
                                <Route path="/wizard" element={<Wizard />} />
                                <Route path="/setup" element={<SetupPage key={user?.username} />} />

                                <Route path="/" element={isAdmin ? <Dashboard /> : <ViewerOverview page="Dashboard" />} />
                                <Route path="/history" element={<CallHistoryPage />} />
                                <Route path="/scheduling" element={<CallSchedulingPage />} />

                                {/* Core Configuration */}
                                <Route path="/providers" element={isAdmin ? <ProvidersPage /> : <ViewerOverview page="Providers" />} />
                                <Route path="/providers/:providerKey" element={isAdmin ? <ProvidersPage /> : <ViewerOverview page="Providers" />} />
                                <Route path="/pipelines" element={<PipelinesPage />} />
                                <Route path="/pipelines/:name" element={<PipelinesPage />} />
                                <Route path="/knowledge" element={<KnowledgePage isAdmin={isAdmin} />} />
                                <Route path="/knowledge/note/new" element={<KnowledgePage isAdmin={isAdmin} />} />
                                <Route path="/knowledge/note/*" element={<KnowledgePage isAdmin={isAdmin} />} />
                                <Route path="/agents" element={isAdmin ? <AgentsPage canDescribe={capabilities.includes('config.approve')} /> : <ViewerOverview page="Agents" />} />
                                <Route path="/agents/new/describe" element={<AgentBuildPage />} />
                                <Route path="/agents/new" element={<AgentEditorPage />} />
                                <Route path="/agents/:slug/edit" element={<AgentEditorPage />} />
                                <Route path="/agents/migration" element={<MigrationStatusPage />} />
                                <Route path="/contexts" element={<LegacyContextsRedirect />} />
                                <Route path="/profiles" element={<ProfilesPage />} />
                                <Route path="/tools" element={<ToolsPage/>} />
                                <Route path="/mcp" element={<LegacySettingsRedirect to="/tools?tab=mcp"/>} />
                                <Route path="/ava-bot" element={<AvaBotPage named={user?.is_recovery === false} capabilities={capabilities} />} />

                                {/* Advanced Settings */}
                                <Route path="/vad" element={<VADPage/>} />
                                <Route path="/streaming" element={<StreamingPage />} />
                                <Route path="/llm" element={<LegacySettingsRedirect to="/models?tab=runtime"/>} />
                                <Route path="/transport" element={<TransportPage />} />
                                <Route path="/barge-in" element={<LegacySettingsRedirect to="/vad#barge-in"/>} />
                                <Route path="/yaml" element={<RawYamlPage />} />

                                {/* System Management */}
                                <Route path="/changes" element={<ChangeHistoryPage readOnly={!isAdmin} />} />
                                <Route path="/users" element={<UsersPage key={user?.username} named={user?.is_recovery === false} />} />
                                <Route path="/my-chat" element={<div key={user?.username} className="space-y-4"><MyChatPanel named={user?.is_recovery === false} capabilities={capabilities} />
                                    <ReportsPanel named={user?.is_recovery === false} admin={isAdmin} capabilities={capabilities}/></div>} />
                                <Route path="/env" element={<EnvPage />} />
                                <Route path="/docker" element={<DockerPage />} />
                                <Route path="/asterisk" element={<LegacySettingsRedirect to="/setup" />} />
                                <Route path="/logs" element={<LogsPage />} />
                                <Route path="/terminal" element={<TerminalPage />} />
                                <Route path="/models" element={<CompatibilityPage page="models"/>} />
                                <Route path="/updates" element={<UpdatesPage />} />

                                {/* Help */}
                                <Route path="/help" element={<HelpPage />} />
                                {isAdmin && apiDocsEnabled && <Route path="/reference/api" element={<ApiDocsPage />} />}

                                {/* Fallback */}
                                <Route path="*" element={<Navigate to="/" replace />} />
                            </Routes>
                        </Suspense></RoutedPageBoundary>
                    </AccessFrame>
                </RequireAuth>
            } />
        </Routes></QuerySessionBoundary>
    );
}

const router = createBrowserRouter([{ path: '*', element: <ApplicationRoutes /> }]);

function App() {
    return <AuthProvider><ConfirmDialogProvider>
        <Toaster position="top-right" richColors closeButton />
        <RouterProvider router={router} />
    </ConfirmDialogProvider></AuthProvider>;
}

export default App;
