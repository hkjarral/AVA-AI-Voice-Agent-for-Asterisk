import React from 'react';
import { AlertCircle, XCircle, CheckCircle, Info } from 'lucide-react';

interface ErrorPanelProps {
    type?: 'error' | 'warning' | 'success' | 'info';
    title?: string;
    message: string;
    details?: string;
    onDismiss?: () => void;
    className?: string;
}

const ErrorPanel: React.FC<ErrorPanelProps> = ({
    type = 'error',
    title,
    message,
    details,
    onDismiss,
    className = ''
}) => {
    const config = {
        error: {
            icon: XCircle,
            bgColor: 'bg-danger-muted',
            borderColor: 'border-danger',
            textColor: 'text-danger',
            iconColor: 'text-danger',
            defaultTitle: 'Error'
        },
        warning: {
            icon: AlertCircle,
            bgColor: 'bg-brand-muted',
            borderColor: 'border-brand-text',
            textColor: 'text-brand-text',
            iconColor: 'text-brand-text',
            defaultTitle: 'Warning'
        },
        success: {
            icon: CheckCircle,
            bgColor: 'bg-success-muted',
            borderColor: 'border-success',
            textColor: 'text-success',
            iconColor: 'text-success',
            defaultTitle: 'Success'
        },
        info: {
            icon: Info,
            bgColor: 'bg-info-muted',
            borderColor: 'border-info',
            textColor: 'text-info',
            iconColor: 'text-info',
            defaultTitle: 'Information'
        }
    };

    const { icon: Icon, bgColor, borderColor, textColor, iconColor, defaultTitle } = config[type];

    return (
        <div className={`rounded-xl border p-4 ${bgColor} ${borderColor} ${className}`}>
            <div className="flex items-start gap-3">
                <Icon className={`w-5 h-5 ${iconColor} flex-shrink-0 mt-0.5`} />
                <div className="flex-1">
                    {(title || defaultTitle) && (
                        <h4 className={`font-semibold ${textColor} mb-1`}>
                            {title || defaultTitle}
                        </h4>
                    )}
                    <p className={`text-sm ${textColor}`}>{message}</p>
                    {details && (
                        <details className="mt-2">
                            <summary className={`text-xs cursor-pointer ${textColor}`}>
                                Technical details
                            </summary>
                            <pre className={`mt-1 text-xs ${textColor} overflow-x-auto p-2 rounded bg-black/10`}>
                                {details}
                            </pre>
                        </details>
                    )}
                </div>
                {onDismiss && (
                    <button
                        onClick={onDismiss}
                        className={`${textColor} transition-opacity`}
                        aria-label="Dismiss"
                    >
                        <XCircle className="w-4 h-4" />
                    </button>
                )}
            </div>
        </div>
    );
};

export default ErrorPanel;
