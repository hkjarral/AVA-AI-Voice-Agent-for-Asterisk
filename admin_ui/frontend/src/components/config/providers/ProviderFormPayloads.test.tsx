// @vitest-environment jsdom
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import '@testing-library/jest-dom/vitest';
import recordings from '../../../pages/__payloads__/ProviderCallbacks.json';
import ModularSubtypeForm from './ModularSubtypeForm';
import { MODULAR_SUBTYPES } from '../../../config/modularProviderSubtypes';
import Azure from './AzureProviderForm';
import Deepgram from './DeepgramProviderForm';
import ElevenLabs from './ElevenLabsProviderForm';
import Generic from './GenericProviderForm';
import GoogleLive from './GoogleLiveProviderForm';
import Grok from './GrokProviderForm';
import Local from './LocalProviderForm';
import Ollama from './OllamaProviderForm';
import OpenAI from './OpenAIProviderForm';
import OpenAIRealtime from './OpenAIRealtimeProviderForm';
import Telnyx from './TelnyxProviderForm';

vi.mock('axios', () => ({ default: { get: vi.fn(() => new Promise(() => {})), isCancel: () => false } }));
vi.mock('../../../hooks/useConfirmDialog', () => ({useConfirmDialog: () => ({confirm: vi.fn()})}));
vi.mock('./ProviderCredentialsCard', () => ({ default: () => null }));

const before = 'original-fixture';
const after = 'updated-fixture';

// Each form supplies this callback to the Providers editor. Ollama historically
// emits a partial update, while the other editors return the full configuration.
const cases = [
    { name:'Azure', Form:Azure, field:'region', defaultValue:'eastus' },
    { name:'Deepgram', Form:Deepgram, field:'base_url', defaultValue:'https://api.deepgram.com' },
    { name:'ElevenLabs', Form:ElevenLabs, field:'voice_id', defaultValue:'21m00Tcm4TlvDq8ikWAM' },
    { name:'Generic', Form:Generic, field:'extra_option', defaultValue:'' },
    { name:'Google Live', Form:GoogleLive, field:'websocket_endpoint', defaultValue:'wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent' },
    { name:'Grok', Form:Grok, field:'base_url', defaultValue:'wss://api.x.ai/v1/realtime' },
    { name:'Local', Form:Local, field:'ws_url', defaultValue:'${LOCAL_WS_URL:-ws://local_ai_server:8765}' },
    { name:'Ollama', Form:Ollama, field:'base_url', defaultValue:'http://localhost:11434' },
    { name:'OpenAI', Form:OpenAI, field:'organization', defaultValue:'' },
    { name:'OpenAI Realtime', Form:OpenAIRealtime, field:'base_url', defaultValue:'wss://api.openai.com/v1/realtime' },
    { name:'Telnyx', Form:Telnyx, field:'chat_base_url', defaultValue:'https://api.telnyx.com/v2/ai' },
];

describe.each(cases)('$name editor', ({ name, Form, field, defaultValue }) => {
    it('provides an accessible name for each visible field', () => {
        const {container} = render(<Form config={{name:'fixture_llm',enabled:true,capabilities:['llm'],[field]:before}} onChange={vi.fn()} />);
        for (const control of container.querySelectorAll('input:not([type="hidden"]):not(.hidden),select,textarea')) {
            const description = control.cloneNode(false) as Element;
            description.removeAttribute('class');
            expect.soft(control, description.outerHTML).toHaveAccessibleName();
        }
    });
    it.each(['edited', 'empty', 'default'] as const)('preserves the recorded %s callback', kind => {
        const onChange = vi.fn();
        const genericDefault = name === 'Generic' && kind === 'default';
        const useOpenAIEndpoint = name === 'OpenAI' && kind === 'default';
        const key = useOpenAIEndpoint ? 'chat_base_url' : field;
        const config = { name:'fixture_llm', enabled:!genericDefault, capabilities:['llm'], [key]:before };
        render(<Form config={config} onChange={onChange} />);
        if (genericDefault) {
            fireEvent.click(screen.getByLabelText('Enabled'));
        } else {
            const input = screen.getByDisplayValue(before);
            const value = kind === 'edited' ? after : kind === 'empty' ? ''
                : useOpenAIEndpoint ? 'https://api.openai.com/v1' : defaultValue;
            fireEvent.change(input, { target:{value} });
        }
        expect(onChange).toHaveBeenCalled();
        const payload = onChange.mock.lastCall![0];
        expect(payload).toEqual(recordings[name as keyof typeof recordings][kind]);
    });
});

describe('modular field callback', () => {
    it.each(['empty', 'default'] as const)('preserves the recorded %s numeric value', kind => {
        const onChange = vi.fn();
        const subtype = MODULAR_SUBTYPES.llm.find(item => item.id === 'deepseek')!;
        render(<ModularSubtypeForm subtype={subtype} config={{temperature:0.91}} onChange={onChange} />);
        fireEvent.change(screen.getByDisplayValue('0.91'), {target:{value:kind === 'empty' ? '' : '0.3'}});
        expect(onChange).toHaveBeenCalled();
        const payload = onChange.mock.lastCall;
        expect(payload).toEqual(recordings.Modular[kind]);
    });
});
