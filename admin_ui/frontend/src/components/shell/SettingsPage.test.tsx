// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import { SettingsPage } from './SettingsPage';
afterEach(cleanup);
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
    expect(screen.getByText('Editor fields').parentElement?.parentElement).toHaveClass('w-full', 'max-w-6xl');
    expect(screen.getByText('Editor fields').parentElement?.parentElement).not.toHaveClass('mx-auto');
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
    expect(screen.getByText('Changes apply to new calls after saving.')).toBeVisible();
});

it('renders custom description content for other settings workflows', () => {
    render(<MemoryRouter><SettingsPage back={{to: '/knowledge', label: 'Back'}} eyebrow="Note"
        name="Support" onSave={vi.fn()} tabs={[]}
        description={<span>Saved notes are searchable after the index rebuilds.</span>}>
        <p>Note fields</p>
    </SettingsPage></MemoryRouter>);
    expect(screen.getByText('Saved notes are searchable after the index rebuilds.')).toBeVisible();
    expect(screen.queryByText('Changes apply to new calls after saving.')).not.toBeInTheDocument();
});
