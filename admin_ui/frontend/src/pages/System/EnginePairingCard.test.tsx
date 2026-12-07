// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {fireEvent,render,screen,waitFor} from '@testing-library/react';
import {beforeEach,expect,it,vi} from 'vitest';
import axios from 'axios';
import EnginePairingCard from './EnginePairingCard';
import {ConfirmDialogProvider} from '../../hooks/useConfirmDialog';

vi.mock('axios');
beforeEach(()=>vi.resetAllMocks());
const mount=()=>render(<ConfirmDialogProvider><EnginePairingCard/></ConfirmDialogProvider>);
it('shows missing pairing and rotates once only after confirmation',async()=>{
  vi.mocked(axios.get).mockResolvedValue({data:{status:'not_paired',mounts:'verified'}});
  vi.mocked(axios.post).mockResolvedValue({data:{status:'paired',mounts:'verified'}});
  mount();expect(await screen.findByText('Engine not paired.')).toBeVisible();
  fireEvent.click(screen.getByRole('button',{name:'Re-pair engine'}));
  expect(axios.post).not.toHaveBeenCalled();
  fireEvent.click(await screen.findByRole('button',{name:'Replace key'}));
  await waitFor(()=>expect(axios.post).toHaveBeenCalledWith('/api/system/engine-pairing/repair'));
  expect(await screen.findByText('Engine paired.')).toBeVisible();
});
it('shows unsafe mount recovery without enabling key rotation',async()=>{
  vi.mocked(axios.get).mockResolvedValue({data:{status:'unavailable',mounts:'unsafe'}});
  mount();expect(await screen.findByText(/correct the trust volume/i)).toBeVisible();
  expect(screen.queryByRole('button',{name:'Re-pair engine'})).toBeNull();
});

it('explains which host and mounts own the trust files before offering repair',async()=>{
  vi.mocked(axios.get).mockResolvedValue({data:{status:'unavailable',mounts:'unsafe'}});
  mount();
  await screen.findByText('Pairing storage unavailable.');
  const guide=screen.getByText('Check or restore engine pairing',{selector:'summary'}).closest('details')!;
  expect(guide.querySelectorAll('ol > li').length).toBeGreaterThanOrEqual(6);
  for(const label of ['loopback','admin.pub','read-only','AAVA_ADMIN_STATE_DIR','agent check','Replace key'])
    expect(guide).toHaveTextContent(label);
  expect(axios.post).not.toHaveBeenCalled();
});
