// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';
import ExternalSetupGuide from './ExternalSetupGuide';

afterEach(cleanup);

it('renders an existing manual section whether or not it is optional', () => {
    render(<><ExternalSetupGuide title="Connect a Slack workspace"/><ExternalSetupGuide optional title="Create and connect a Telegram bot"/></>);
    expect(screen.getByText('Connect a Slack workspace', {selector: 'summary'})).toBeVisible();
    expect(screen.getByText('Create and connect a Telegram bot', {selector: 'summary'})).toBeVisible();
});

it('renders nothing for an optional title the manual does not have yet', () => {
    const {container} = render(<ExternalSetupGuide optional title="A section that has not been written"/>);
    expect(container).toBeEmptyDOMElement();
});

it('still refuses a required title that is missing', () => {
    expect(() => render(<ExternalSetupGuide title="A section that has not been written"/>)).toThrow(/Missing setup instructions/);
});

it('can label the disclosure differently from the manual section and stays collapsed by default', () => {
    render(<ExternalSetupGuide title="Enter an AVA Bot license" summary="How to get a key"/>);
    const summary = screen.getByText('How to get a key', {selector: 'summary'});
    expect(summary.closest('details')).not.toHaveAttribute('open');
    expect(screen.queryByText('Enter an AVA Bot license', {selector: 'summary'})).toBeNull();
});
