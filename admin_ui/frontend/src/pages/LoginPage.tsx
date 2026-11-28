import HelpTooltip from '../components/ui/HelpTooltip';
import { TextInput } from '@/components/ui';
import React, { useState } from 'react';
import { useNavigate, useLocation } from 'react-router-dom';
import { useAuth } from '../auth/AuthContext';
import { Lock, User, AlertCircle } from 'lucide-react';

const LoginPage: React.FC = () => {
    const [username, setUsername] = useState('');
    const [password, setPassword] = useState('');
    const [error, setError] = useState('');
    const [loading, setLoading] = useState(false);
    const { login, recoveryPasswordChanged } = useAuth();
    const navigate = useNavigate();
    const location = useLocation();

    const previous = location.state?.from;
    const from = previous?.pathname === '/call-recording' && /^#[A-Za-z0-9_-]{43}$/.test(previous.hash)
        ? '/call-recording' + previous.hash : previous?.pathname || '/';

    const handleSubmit = async (e: React.FormEvent) => {
        e.preventDefault();
        setError('');
        setLoading(true);
        try {
            await login(username, password);
            navigate(from, { replace: true });
        } catch (err) {
            setError('Invalid username or password');
        } finally {
            setLoading(false);
        }
    };

    return (
        <div className="min-h-screen flex items-center justify-center bg-background p-4">
            <div className="w-full max-w-md space-y-8 bg-card p-8 rounded-lg border border-border shadow-lg">
                <div className="text-center">
                    <div className="flex items-center justify-center mb-4">
                        <img
                            src="/mascot_transparent.png"
                            alt="AVA Mascot"
                            className="w-24 h-auto relative z-10 -mr-6"
                        />
                        <h2 className="text-3xl font-bold text-foreground relative z-0">Asterisk AI Voice Agent</h2>
                    </div>
                    <p className="mt-2 text-sm text-muted-foreground">
                        Sign in to manage your AI Voice Agent
                    </p>
                </div>

                {recoveryPasswordChanged && (
                    <p role="status" className="rounded-md border border-border p-3 text-sm">
                        Password updated. Sign in with your new password.
                    </p>
                )}
                {error && (
                    <div className="bg-destructive/10 border border-destructive/20 text-destructive p-3 rounded-md flex items-center gap-2 text-sm">
                        <AlertCircle className="w-4 h-4" />
                        {error}
                    </div>
                )}

                <form className="mt-8 space-y-6" onSubmit={handleSubmit}>
                    <div className="space-y-4">
                        <div className="relative [&>.inline-block]:absolute [&>.inline-block]:right-3 [&>.inline-block]:top-3 [&>.inline-block]:z-10">
                            <label htmlFor="username" className="sr-only">Username</label><HelpTooltip ariaLabel="Help for this setting" content="Your AVA operator account name."/>
                            <div className="relative">
                                <div className="absolute inset-y-0 left-0 pl-3 flex items-center pointer-events-none">
                                    <User className="h-5 w-5 text-muted-foreground" />
                                </div>
                                <TextInput
                                    id="username"
                                    name="username"
                                    type="text"
                                    required
                                    className="appearance-none relative block pl-10 pr-10 placeholder-muted-foreground text-foreground focus:outline-none focus:border-primary sm:text-sm"
                                    placeholder="Username"
                                    value={username}
                                    onChange={(e) => setUsername(e.target.value)}
                                />
                            </div>
                        </div>
                        <div className="relative [&>.inline-block]:absolute [&>.inline-block]:right-3 [&>.inline-block]:top-3 [&>.inline-block]:z-10">
                            <label htmlFor="password" className="sr-only">Password</label><HelpTooltip ariaLabel="Help for this setting" content="Password for this operator account."/>
                            <div className="relative">
                                <div className="absolute inset-y-0 left-0 pl-3 flex items-center pointer-events-none">
                                    <Lock className="h-5 w-5 text-muted-foreground" />
                                </div>
                                <TextInput
                                    id="password"
                                    name="password"
                                    type="password"
                                    required
                                    className="appearance-none relative block pl-10 pr-10 placeholder-muted-foreground text-foreground focus:outline-none focus:border-primary sm:text-sm"
                                    placeholder="Password"
                                    value={password}
                                    onChange={(e) => setPassword(e.target.value)}
                                />
                            </div>
                        </div>
                    </div>

                    <div>
                        <button
                            type="submit"
                            disabled={loading}
                            className="group relative w-full flex justify-center py-2 px-4 border border-transparent text-sm font-medium rounded-md text-primary-foreground bg-primary hover:bg-primary/90 focus:outline-none focus:ring-2 focus:ring-offset-2 focus:ring-primary disabled:opacity-70 disabled:cursor-not-allowed"
                        >
                            {loading ? 'Signing in...' : 'Sign in'}
                        </button>
                    </div>
                </form>
            </div>
        </div>
    );
};

export default LoginPage;
