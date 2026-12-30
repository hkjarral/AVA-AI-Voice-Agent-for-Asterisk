import React, { createContext, useContext, useState, useEffect } from 'react';
import axios, { AxiosHeaders } from 'axios';
import { toast } from 'sonner';

// Decode the `exp` claim (seconds since epoch) from a JWT without verifying it.
// Returns null if the token is malformed or has no exp.
const getTokenExpiry = (jwt: string): number | null => {
    try {
        const payload = JSON.parse(atob(jwt.split('.')[1]));
        return typeof payload.exp === 'number' ? payload.exp : null;
    } catch {
        return null;
    }
};

interface User {
    username: string;
    disabled?: boolean;
    is_recovery?: boolean;
    role: 'admin' | 'viewer';
    api_docs_enabled?: boolean;
    capabilities: string[];
}

interface AuthContextType {
    user: User | null;
    token: string | null;
    isAdmin: boolean;
    apiDocsEnabled: boolean;
    hadExistingSession: boolean;
    hadNavigationPreferences: boolean;
    capabilities: string[];
    login: (username: string, password: string) => Promise<void>;
    logout: () => void;
    changePassword: (oldPassword: string, newPassword: string) => Promise<'sign-in' | 'renewed'>;
    recoveryPasswordChanged: boolean;
    isAuthenticated: boolean;
    loading: boolean;
    mustChangePassword: boolean;
}

const AuthContext = createContext<AuthContextType | null>(null);

export const AuthProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
    const [user, setUser] = useState<User | null>(null);
    const [token, setToken] = useState<string | null>(localStorage.getItem('token'));
    // Capture upgrade signals before a first login or a child writes new defaults.
    const [initialToken] = useState(token);
    const [hadNavigationPreferences] = useState(() => {
        try { return Array.from({length:localStorage.length}, (_, index) => localStorage.key(index)).some(key => key?.startsWith('ava.') || key === 'ava-theme' || key === 'ava-sidebar-collapsed'); }
        catch { return false; }
    });
    const [hadExistingSession, setHadExistingSession] = useState(false);
    const [loading, setLoading] = useState(true);
    const [mustChangePassword, setMustChangePassword] = useState(false);
    const [recoveryPasswordChanged,setRecoveryPasswordChanged] = useState(false);

    // Ensure auth headers are available synchronously during initial render.
    // Many pages fetch config on mount; relying only on async interceptor setup can race and produce 401s + empty UI.
    if (token) {
        axios.defaults.headers.common.Authorization = `Bearer ${token}`;
    } else {
        delete axios.defaults.headers.common.Authorization;
    }

    useEffect(() => {
        let active = true;
        if (token) {
            // Verify token and get user info
            axios.get('/api/auth/me', {
                headers: { Authorization: `Bearer ${token}` }
            })
                .then(response => {
                    if (!active || token !== localStorage.getItem('token')) return;
                    setUser(response.data);
                    setHadExistingSession(token === initialToken);
                    setMustChangePassword(response.data.must_change_password || false);
                    setLoading(false);
                })
                .catch(() => {
                    if (!active || token !== localStorage.getItem('token')) return;
                    logout();
                    setLoading(false);
                });
        } else {
            setLoading(false);
        }
        return () => { active = false; };
    }, [token]);

    const login = async (username: string, password: string) => {
        const previousToken = localStorage.getItem('token');
        const formData = new FormData();
        formData.append('username', username);
        formData.append('password', password);

        const response = await axios.post('/api/auth/login', formData);
        // Another tab can replace or end the session during a password renewal.
        if (localStorage.getItem('token') !== previousToken) return;
        const newToken = response.data.access_token;
        const needsPasswordChange = response.data.must_change_password || false;

        setRecoveryPasswordChanged(false);
        setLoading(true);
        setUser(null);
        localStorage.setItem('token', newToken);
        setToken(newToken);
        setMustChangePassword(needsPasswordChange);

    };

    const logout = () => {
        localStorage.removeItem('token');
        setToken(null);
        setUser(null);
        setMustChangePassword(false);
    };

    useEffect(() => {
        const syncSession = (event: StorageEvent) => {
            if (event.storageArea && event.storageArea !== localStorage) return;
            if (event.key !== null && event.key !== 'token') return;
            const next = localStorage.getItem('token');
            if (next === token) return;
            setRecoveryPasswordChanged(false);
            setUser(null);
            setMustChangePassword(false);
            setLoading(Boolean(next));
            setToken(next);
        };
        window.addEventListener('storage', syncSession);
        return () => window.removeEventListener('storage', syncSession);
    }, [token]);

    const changePassword = async (oldPassword: string, newPassword: string) => {
        await axios.post('/api/auth/change-password', {
            old_password: oldPassword,
            new_password: newPassword
        }, {
            headers: { Authorization: `Bearer ${token}` }
        });
        // Older /me responses also represent the single host recovery account.
        if (user?.is_recovery !== false) {
            if (token === localStorage.getItem('token')) {
                setRecoveryPasswordChanged(true);
                logout();
            }
            return 'sign-in' as const;
        }
        if (token === localStorage.getItem('token')) await login(user.username, newPassword);
        return 'renewed' as const;
    };

    // Add interceptor to attach token to all requests
    useEffect(() => {
        const interceptor = axios.interceptors.request.use(config => {
            if (!config.headers) {
                config.headers = new AxiosHeaders();
            }
            if (token && !(config.headers as any).Authorization) {
                (config.headers as any).Authorization = `Bearer ${token}`;
            }
            return config;
        });

        return () => {
            axios.interceptors.request.eject(interceptor);
        };
    }, [token]);

    // Proactively warn before the token expires so the operator can re-login
    // without losing in-progress form state to an abrupt 401 logout.
    useEffect(() => {
        if (!token) return;

        const exp = getTokenExpiry(token);
        if (!exp) return;

        const msUntilExpiry = exp * 1000 - Date.now();
        const warnLeadMs = 5 * 60 * 1000; // warn 5 minutes before expiry
        const msUntilWarn = msUntilExpiry - warnLeadMs;

        // Already within the warning window (but not yet expired): warn now.
        if (msUntilExpiry > 0 && msUntilWarn <= 0) {
            toast.warning('Your session is about to expire. Save your work and log in again to avoid losing changes.', {
                duration: 10000,
            });
            return;
        }

        if (msUntilWarn <= 0) return; // already expired; 401 handling will log out

        const timer = setTimeout(() => {
            toast.warning('Your session will expire soon. Save your work and log in again to avoid losing changes.', {
                duration: 10000,
            });
        }, msUntilWarn);

        return () => clearTimeout(timer);
    }, [token]);

    // Add interceptor to handle 401s
    useEffect(() => {
        const interceptor = axios.interceptors.response.use(
            response => response,
            error => {
                // A rejected backup password leaves the authenticated editor session active.
                const current = localStorage.getItem('token');
                const authorization = error.config?.headers?.Authorization ?? error.config?.headers?.authorization;
                if (current && authorization === `Bearer ${current}` && error.response?.status === 401 &&
                    error.response.headers?.['x-ava-reauthentication'] !== 'required') {
                    logout();
                }
                return Promise.reject(error);
            }
        );

        return () => {
            axios.interceptors.response.eject(interceptor);
        };
    }, []);

    return (
        <AuthContext.Provider value={{ user, token, hadExistingSession, hadNavigationPreferences, isAdmin: user?.role === 'admin',
            apiDocsEnabled: user?.api_docs_enabled === true,
            capabilities: user?.capabilities ?? [], login, logout, changePassword, isAuthenticated: !!user, loading, mustChangePassword, recoveryPasswordChanged }}>
            {children}
        </AuthContext.Provider>
    );
};

export const useAuth = () => {
    const context = useContext(AuthContext);
    if (!context) {
        throw new Error('useAuth must be used within an AuthProvider');
    }
    return context;
};
