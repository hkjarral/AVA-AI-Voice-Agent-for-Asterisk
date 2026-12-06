// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';
import FrogmanMembers from './FrogmanMembers';
afterEach(cleanup);
it('explains why changes are manual without offering a PBX write control', () => {
    render(<FrogmanMembers connectionVersion={1} groupVersion={1}/>);
    expect(screen.getByText(/AVA can’t make this change safely in this version, because Frogman can’t confirm the list wasn’t changed by someone else in the meantime/)).toBeVisible();
    expect(screen.getByRole('button', {name: 'Show current members'})).toBeDisabled();
    expect(screen.getByText(/In FreePBX, open Applications/)).toBeVisible();
    expect(screen.queryByRole('button', {name: /Apply|Save|Change members/})).toBeNull();
});
