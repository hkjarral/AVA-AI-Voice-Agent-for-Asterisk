// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { expect, it, vi } from 'vitest';
import { SettingsPage } from './SettingsPage';
it('renders the supplied lifecycle actions instead of its fallback Save', () => {
    render(
        <MemoryRouter>
            <SettingsPage
                back={{ to: '/agents', label: 'Back to agents' }}
                eyebrow="Agent settings"
                name="Desk"
                onSave={vi.fn()}
                tabs={[{ id: 'general', label: 'General' }]}
                actions={<button>Save Changes</button>}
            >
                <p>Editor fields</p>
            </SettingsPage>
        </MemoryRouter>
    );
    expect(screen.getByRole('button', { name: 'Save Changes' })).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Save' })).toBeNull();
    expect(screen.getByRole('tab', { name: 'General' })).toBeVisible();
});
it('keeps the default Save for existing settings pages', () => {
    render(
        <MemoryRouter>
            <SettingsPage
                back={{ to: '/agents', label: 'Back' }}
                eyebrow="Settings"
                name="Other"
                onSave={vi.fn()}
                tabs={[]}
            >
                <p>Fields</p>
            </SettingsPage>
        </MemoryRouter>
    );
    expect(screen.getByRole('button', { name: 'Save' })).toBeVisible();
});
