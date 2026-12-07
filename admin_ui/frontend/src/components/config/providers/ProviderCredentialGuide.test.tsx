import {describe, expect, it} from 'vitest';
import {endpointCredentialProcedure} from './ProviderCredentialGuide';

describe('endpoint credential issuer host matching', () => {
    it.each([
        ['https://api.openai.com/v1', 'OpenAI'],
        ['wss://api.openai.com/v1/realtime', 'OpenAI'],
        ['https://eu-speech.googleapis.com/v1', 'Google Cloud Speech-to-Text'],
        ['https://us-speech.googleapis.com/v1', 'Google Cloud Speech-to-Text'],
        ['https://api.openai.com.evil.invalid/v1', 'your inference endpoint'],
        ['https://api.openai.com:8443/v1', 'your inference endpoint'],
        ['ftp://api.openai.com/v1', 'your inference endpoint'],
    ])('maps %s without changing endpoint validation', (url, issuer) => {
        expect(endpointCredentialProcedure(url)).toBe(issuer);
    });
});
