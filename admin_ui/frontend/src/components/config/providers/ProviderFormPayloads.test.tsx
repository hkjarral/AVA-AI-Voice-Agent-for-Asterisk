// @vitest-environment jsdom
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import '@testing-library/jest-dom/vitest';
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
    { name:'Azure', Form:Azure, field:'region' },
    { name:'Deepgram', Form:Deepgram, field:'base_url' },
    { name:'ElevenLabs', Form:ElevenLabs, field:'voice_id' },
    { name:'Generic', Form:Generic, field:'extra_option' },
    { name:'Google Live', Form:GoogleLive, field:'websocket_endpoint' },
    { name:'Grok', Form:Grok, field:'base_url' },
    { name:'Local', Form:Local, field:'ws_url' },
    { name:'Ollama', Form:Ollama, field:'base_url' },
    { name:'OpenAI', Form:OpenAI, field:'organization' },
    { name:'OpenAI Realtime', Form:OpenAIRealtime, field:'base_url' },
    { name:'Telnyx', Form:Telnyx, field:'chat_base_url' },
];

describe.each(cases)('$name editor', ({ name, Form, field }) => {
    it('provides an accessible name for each visible field', () => {
        const {container} = render(<Form config={{name:'fixture_llm',enabled:true,capabilities:['llm'],[field]:before}} onChange={vi.fn()} />);
        for (const control of container.querySelectorAll('input:not([type="hidden"]):not(.hidden),select,textarea')) {
            const description = control.cloneNode(false) as Element;
            description.removeAttribute('class');
            expect.soft(control, description.outerHTML).toHaveAccessibleName();
        }
    });
    it('preserves the provider configuration passed to Save', () => {
        const onChange = vi.fn();
        const config = { name:'fixture_llm', enabled:true, capabilities:['llm'], [field]:before };
        render(<Form config={config} onChange={onChange} />);
        fireEvent.change(screen.getByDisplayValue(before), { target:{value:after} });
        expect(onChange).toHaveBeenLastCalledWith(name === 'Ollama' ? { [field]:after } : { ...config, [field]:after });
    });
});
