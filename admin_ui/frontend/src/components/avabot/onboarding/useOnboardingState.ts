import { useCallback, useEffect, useState } from 'react';
import type { Channel } from '../../../api/avaBotOnboarding';
import { isLanguage } from '../../../utils/languages';

export type WhatsAppMode = 'dedicated' | 'own' | 'cloud';
/** `language` is a reply-language code, or '' for Auto (follows the chat app). */
export type OnboardingState = { step: 1 | 2 | 3 | 4 | 5; channel: Channel; wamode: WhatsAppMode; botName: string; bizName: string; language: string };

export const STORAGE_KEY = 'ava.onboarding';
const fresh: OnboardingState = {step: 1, channel: 'telegram', wamode: 'dedicated', botName: 'AVA', bizName: '', language: ''};

/** Read only the known, non-secret fields; anything else in storage is ignored. */
function read(initialStep?: OnboardingState['step']): OnboardingState {
    let saved: Partial<OnboardingState> = {};
    try { saved = JSON.parse(sessionStorage.getItem(STORAGE_KEY) || '{}') ?? {}; } catch { saved = {}; }
    const step = initialStep ?? ([1, 2, 3, 4, 5].includes(saved.step as number) ? saved.step! : fresh.step);
    return {
        step,
        channel: (['telegram', 'slack', 'whatsapp'] as const).includes(saved.channel as Channel) ? saved.channel! : fresh.channel,
        wamode: (['dedicated', 'own', 'cloud'] as const).includes(saved.wamode as WhatsAppMode) ? saved.wamode! : fresh.wamode,
        botName: typeof saved.botName === 'string' ? saved.botName.slice(0, 60) : fresh.botName,
        bizName: typeof saved.bizName === 'string' ? saved.bizName.slice(0, 100) : fresh.bizName,
        language: isLanguage(saved.language) ? saved.language : fresh.language,
    };
}

export function useOnboardingState(initialStep?: OnboardingState['step']) {
    const [state, setState] = useState<OnboardingState>(() => read(initialStep));
    useEffect(() => {
        const {step, channel, wamode, botName, bizName, language} = state;
        try { sessionStorage.setItem(STORAGE_KEY, JSON.stringify({step, channel, wamode, botName, bizName, language})); } catch { /* storage unavailable */ }
    }, [state]);
    const update = useCallback((change: Partial<OnboardingState>) => setState(old => ({...old, ...change})), []);
    const clear = useCallback(() => { try { sessionStorage.removeItem(STORAGE_KEY); } catch { /* storage unavailable */ } }, []);
    return {state, update, clear};
}
