import HelpTooltip from '../components/ui/HelpTooltip';
import React, { useState, useCallback, createContext, useContext, ReactNode, useRef } from 'react';
import {
    AlertDialog,
    AlertDialogContent,
    AlertDialogHeader,
    AlertDialogFooter,
    AlertDialogTitle,
    AlertDialogDescription,
    AlertDialogAction,
    AlertDialogCancel,
} from '../components/ui/AlertDialog';

interface ConfirmDialogOptions {
    title: string;
    description: string;
    impact?: {containers: readonly string[]; callsInProgress: number | null; downtime: string};
    confirmText?: string;
    cancelText?: string;
    variant?: 'destructive' | 'default';
}

interface ConfirmDialogContextType {
    confirm: (options: ConfirmDialogOptions) => Promise<boolean>;
}

const ConfirmDialogContext = createContext<ConfirmDialogContextType | null>(null);

export const useConfirmDialog = () => {
    const context = useContext(ConfirmDialogContext);
    if (!context) {
        throw new Error('useConfirmDialog must be used within a ConfirmDialogProvider');
    }
    return context;
};

interface ConfirmDialogProviderProps {
    children: ReactNode;
}

export const ConfirmDialogProvider: React.FC<ConfirmDialogProviderProps> = ({ children }) => {
    const [isOpen, setIsOpen] = useState(false);
    const [options, setOptions] = useState<ConfirmDialogOptions>({
        title: '',
        description: '',
    });
    const resolveRef = useRef<((value: boolean) => void) | null>(null);

    const finalize = useCallback((value: boolean) => {
        const resolver = resolveRef.current;
        if (!resolver) return;
        resolveRef.current = null;
        setIsOpen(false);
        resolver(value);
    }, []);

    const confirm = useCallback((opts: ConfirmDialogOptions): Promise<boolean> => {
        if (resolveRef.current) {
            return Promise.resolve(false);
        }
        setOptions(opts);
        setIsOpen(true);
        return new Promise<boolean>((resolve) => {
            resolveRef.current = resolve;
        });
    }, []);

    const handleConfirm = useCallback(() => {
        finalize(true);
    }, [finalize]);

    const handleCancel = useCallback(() => {
        finalize(false);
    }, [finalize]);

    const actionClassName = options.variant === 'destructive' 
        ? 'bg-destructive text-destructive-foreground hover:bg-destructive/90'
        : 'bg-primary text-primary-foreground hover:bg-primary/90';

    return (
        <ConfirmDialogContext.Provider value={{ confirm }}>
            {children}
            <AlertDialog open={isOpen} onOpenChange={(open) => !open && handleCancel()}>
                <AlertDialogContent
                    onEscapeKeyDown={(event) => event.preventDefault()}
                >
                    <AlertDialogHeader>
                        <AlertDialogTitle>{options.title}</AlertDialogTitle>
                        <AlertDialogDescription className="whitespace-pre-wrap">
                            {options.description}
                        </AlertDialogDescription>
                    </AlertDialogHeader>
                    {options.impact && <dl className="space-y-2 text-sm">
                        <div className="flex justify-between gap-4"><dt>Containers affected</dt><dd>{options.impact.containers.join(', ') || 'None'}</dd></div>
                        <div className="flex justify-between gap-4"><dt>Calls in progress <HelpTooltip content="Calls on this server that a restart would drop." ariaLabel="Calls in progress help"/></dt><dd className={options.impact.callsInProgress !== null && options.impact.callsInProgress > 0 ? 'text-destructive font-semibold' : ''}>{options.impact.callsInProgress ?? 'Unknown'}</dd></div>
                        <div className="flex justify-between gap-4"><dt>Downtime</dt><dd>{options.impact.downtime}</dd></div>
                    </dl>}

                    <AlertDialogFooter>
                        <AlertDialogCancel onClick={handleCancel}>
                            {options.cancelText || 'Cancel'}
                        </AlertDialogCancel>
                        <AlertDialogAction onClick={handleConfirm} className={actionClassName}>
                            {options.confirmText || 'Confirm'}
                        </AlertDialogAction>
                    </AlertDialogFooter>
                </AlertDialogContent>
            </AlertDialog>
        </ConfirmDialogContext.Provider>
    );
};
