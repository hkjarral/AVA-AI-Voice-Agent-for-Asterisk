// @vitest-environment jsdom
import { useState } from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { describe, expect, it, vi } from 'vitest';
import OpenAIRealtimeProviderForm from './OpenAIRealtimeProviderForm';

vi.mock('./ProviderCredentialsCard', () => ({ default: () => null, applyCredentialPatch: vi.fn() }));

const server = { type: 'server_vad', threshold: 0, silence_duration_ms: 1200, prefix_padding_ms: 0 };

function Editor({ initial, saved }: { initial: Record<string, any>; saved: (value: any) => void }) {
    const [config, setConfig] = useState(initial);
    return <><OpenAIRealtimeProviderForm config={config} onChange={setConfig} /><button onClick={() => saved(config)}>Save fixture</button></>;
}

describe('OpenAI-only input processing controls', () => {
    it('opts into a one-call mini fallback without replacing the selected model', () => {
        const saved = vi.fn();
        render(<Editor initial={{ model: 'gpt-realtime-2' }} saved={saved} />);
        const toggle = screen.getByLabelText('Allow mini fallback');
        expect(toggle).not.toBeChecked();
        fireEvent.click(toggle);
        fireEvent.click(screen.getByText('Save fixture'));
        expect(saved).toHaveBeenCalledWith({ model: 'gpt-realtime-2', allow_mini_fallback: true });
    });

    it('switches modes without losing zero values, server tuning, or unrelated settings', () => {
        const saved = vi.fn();
        render(<Editor initial={{ turn_detection: server, model: 'gpt-realtime', custom: 'keep' }} saved={saved} />);
        expect(screen.getByLabelText('Threshold (0.0 - 1.0)')).toHaveValue(0);
        expect(screen.getByLabelText('Prefix Padding (ms)')).toHaveValue(0);
        fireEvent.change(screen.getByLabelText('Type'), { target: { value: 'semantic_vad' } });
        expect(screen.queryByLabelText('Threshold (0.0 - 1.0)')).not.toBeInTheDocument();
        expect(screen.getByLabelText('Eagerness')).toHaveValue('auto');
        fireEvent.change(screen.getByLabelText('Eagerness'), { target: { value: 'low' } });
        fireEvent.change(screen.getByLabelText('Type'), { target: { value: 'server_vad' } });
        expect(screen.getByLabelText('Silence Duration (ms)')).toHaveValue(1200);
        fireEvent.click(screen.getByText('Save fixture'));
        expect(saved).toHaveBeenCalledWith({ turn_detection: { ...server, eagerness: 'low' }, model: 'gpt-realtime', custom: 'keep' });
    });

    it('saves noise mode, supports zero/empty strength, and explicitly disables it', () => {
        const saved = vi.fn();
        render(<Editor initial={{ turn_detection: server }} saved={saved} />);
        expect(screen.getByLabelText('Input Noise Reduction')).toHaveValue('off');
        fireEvent.change(screen.getByLabelText('Input Noise Reduction'), { target: { value: 'near_field' } });
        fireEvent.change(screen.getByLabelText('Noise Reduction Strength (0.0 - 1.0)'), { target: { value: '0' } });
        fireEvent.click(screen.getByText('Save fixture'));
        expect(saved.mock.lastCall![0].noise_reduction).toEqual({ type: 'near_field', strength: 0 });
        fireEvent.change(screen.getByLabelText('Input Noise Reduction'), { target: { value: 'far_field' } });
        expect(screen.getByLabelText('Noise Reduction Strength (0.0 - 1.0)')).toHaveValue(0);
        fireEvent.change(screen.getByLabelText('Noise Reduction Strength (0.0 - 1.0)'), { target: { value: '' } });
        fireEvent.click(screen.getByText('Save fixture'));
        expect(saved.mock.lastCall![0].noise_reduction).toEqual({ type: 'far_field', strength: null });
        fireEvent.change(screen.getByLabelText('Input Noise Reduction'), { target: { value: 'off' } });
        fireEvent.click(screen.getByText('Save fixture'));
        expect(saved.mock.lastCall![0].noise_reduction).toBeNull();
        expect(screen.queryByLabelText('Noise Reduction Strength (0.0 - 1.0)')).not.toBeInTheDocument();
    });

    it('reopens saved semantic/noise settings without emitting changes', () => {
        const onChange = vi.fn();
        render(<OpenAIRealtimeProviderForm config={{ turn_detection: { type: 'semantic_vad', eagerness: 'high' }, noise_reduction: { type: 'far_field', strength: 0.4 } }} onChange={onChange} />);
        expect(screen.getByLabelText('Type')).toHaveValue('semantic_vad');
        expect(screen.getByLabelText('Eagerness')).toHaveValue('high');
        expect(screen.getByLabelText('Input Noise Reduction')).toHaveValue('far_field');
        expect(screen.getByLabelText('Noise Reduction Strength (0.0 - 1.0)')).toHaveValue(0.4);
        expect(onChange).not.toHaveBeenCalled();
    });

    it('mirrors omitted versus partial runtime server defaults', () => {
        const saved = vi.fn();
        render(<Editor initial={{}} saved={saved} />);
        expect(screen.getByLabelText('Silence Duration (ms)')).toHaveValue(500);
        expect(screen.getByLabelText('Prefix Padding (ms)')).toHaveValue(300);
        fireEvent.change(screen.getByLabelText('Threshold (0.0 - 1.0)'), { target: { value: '0.7' } });
        fireEvent.click(screen.getByText('Save fixture'));
        expect(saved.mock.lastCall![0].turn_detection).toEqual({ type: 'server_vad', threshold: 0.7, silence_duration_ms: 500, prefix_padding_ms: 300 });
    });

    it('shows an unsupported saved manual mode and disables beta-only selections', () => {
        render(<OpenAIRealtimeProviderForm config={{ api_version: 'beta', turn_detection: { type: 'none' } }} onChange={vi.fn()} />);
        expect(screen.getByRole('option', { name: 'Unsupported saved mode: none' })).toBeDisabled();
        expect(screen.getByRole('option', { name: 'Semantic VAD' })).toBeDisabled();
        expect(screen.getByLabelText('Input Noise Reduction')).toBeDisabled();
        expect(screen.queryByRole('option', { name: 'None (Push to Talk)' })).not.toBeInTheDocument();
    });
});
