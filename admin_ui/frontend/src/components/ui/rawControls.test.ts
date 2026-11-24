/// <reference types="vite/client" />
import { expect, it } from 'vitest';
import ts from 'typescript';

// Every migration removes its entry. Review any new raw HTML control here.
const RAW_CONTROL_ALLOWLIST: Record<string, number> = {
    'components/CommandPalette.tsx': 1,
    'components/SetupHandoff.tsx': 3,
    'components/agents/AgentAvatar.tsx': 1,
    'components/agents/AgentForm.tsx': 9,
    'components/agents/AgentToolPicker.tsx': 1,
    'components/agents/ResourceAccessEditor.tsx': 2,
    'components/agents/TransferAccessEditor.tsx': 3,
    'components/assistant/AskAvaDrawer.tsx': 1,
    'components/calls/CallRecordingPlayer.tsx': 1,
    'components/config/A2AToolFields.tsx': 1,
    'components/config/CalendlyToolForm.tsx': 16,
    'components/config/EmailTemplateModal.lifecycle.test.tsx': 1,
    'components/config/EmailTemplateModal.tsx': 1,
    'components/config/EndpointDiscoveryModal.tsx': 1,
    'components/config/HTTPTemplateGuidance.tsx': 1,
    'components/config/HTTPToolForm.tsx': 21,
    'components/config/MicrosoftBookingSettings.tsx': 2,
    'components/config/PipelineForm.tsx': 5,
    'components/config/PushoverToolFields.tsx': 1,
    'components/config/ToolForm.tsx': 31,
    'components/config/TransferHandoffFields.tsx': 4,
    'components/config/providers/AzureProviderForm.tsx': 26,
    'components/config/providers/ConnectionRecoveryFields.tsx': 1,
    'components/config/providers/DeepgramProviderForm.tsx': 26,
    'components/config/providers/ElevenLabsProviderForm.tsx': 11,
    'components/config/providers/GenericProviderForm.tsx': 4,
    'components/config/providers/GoogleLiveProviderForm.tsx': 42,
    'components/config/providers/GrokProviderForm.tsx': 23,
    'components/config/providers/LocalProviderForm.tsx': 35,
    'components/config/providers/OllamaProviderForm.tsx': 6,
    'components/config/providers/OpenAIProviderForm.tsx': 25,
    'components/config/providers/OpenAIRealtimeProviderForm.tsx': 30,
    'components/config/providers/OutputResamplerField.tsx': 1,
    'components/config/providers/ProviderCredentialsCard.tsx': 1,
    'components/config/providers/TelnyxProviderForm.tsx': 7,
    'components/logs/CallTroubleshootView.tsx': 2,
    'components/models/CustomModelsPanel.tsx': 8,
    'components/outbound/VicidialRemoteAgentsTab.tsx': 11,
    'pages/Advanced/LLMPage.tsx': 5,
    'pages/Advanced/RawYamlPage.recovery.test.tsx': 1,
    'pages/Advanced/RawYamlPage.tsx': 3,
    'pages/Advanced/VADPage.tsx': 1,
    'pages/AgentsPage.tsx': 4,
    'pages/CallHistoryPage.tsx': 14,
    'pages/CallSchedulingPage.tsx': 27,
    'pages/ConfigPages.pendingActions.test.tsx': 1,
    'pages/HelpPage.tsx': 1,
    'pages/LoginPage.tsx': 2,
    'pages/MCPPage.tsx': 5,
    'pages/PipelinesPage.tsx': 1,
    'pages/ProvidersPage.tsx': 10,
    'pages/System/ApiTokensCard.tsx': 4,
    'pages/System/ChangeHistoryPage.tsx': 1,
    'pages/System/EnvPage.tsx': 3,
    'pages/System/LogsPage.tsx': 22,
    'pages/System/ModelsPage.tsx': 18,
    'pages/System/TerminalPage.tsx': 1,
    'pages/System/UpdatesPage.tsx': 11,
    'pages/System/UsersPage.tsx': 4,
    'pages/ToolsPage.test.tsx': 1,
    'pages/ToolsPage.tsx': 2,
    'pages/Wizard.tsx': 32,
};

const sources = import.meta.glob<string>('/src/**/*.tsx', { eager: true, query: '?raw', import: 'default' });

function countControls(source: string): number {
    const ast = ts.createSourceFile('form.tsx', source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
    let total = 0;
    function visit(node: ts.Node) {
        if ((ts.isJsxOpeningElement(node) || ts.isJsxSelfClosingElement(node)) &&
            ts.isIdentifier(node.tagName) && ['input', 'select', 'textarea'].includes(node.tagName.text)) {
            total++;
        }
        ts.forEachChild(node, visit);
    }
    visit(ast);
    return total;
}

it('uses the shared controls outside components/ui; remove or shrink entries as forms migrate', () => {
    const actual: Record<string, number> = {};
    for (const [path, source] of Object.entries(sources)) {
        const file = path.slice('/src/'.length);
        if (file.startsWith('components/ui/')) continue;
        const count = countControls(source);
        if (count) actual[file] = count;
    }
    expect(actual).toEqual(RAW_CONTROL_ALLOWLIST);
});
