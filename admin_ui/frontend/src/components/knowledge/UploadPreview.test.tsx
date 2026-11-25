// @vitest-environment jsdom
import { render, screen, fireEvent } from '@testing-library/react';
import axios from 'axios';
import { expect, it, vi } from 'vitest';
import { UploadPreview } from './UploadPreview';

vi.mock('axios', () => ({ default: { get: vi.fn(), post: vi.fn() } }));
it('checks isolation before offering any file picker and explains the manual path', async () => {
    vi.mocked(axios.get)
        .mockResolvedValueOnce({ data: { status: 'unavailable', message: 'This host cannot safely import files. Choose New note and paste the text.' } })
        .mockResolvedValueOnce({ data: { status: 'ready', message: 'Document import is ready.' } });
    render(<UploadPreview folders={['General']} onAccepted={() => {}} />);
    expect(screen.queryByLabelText('Upload a file')).toBeNull();
    expect(await screen.findByText(/This host cannot safely/)).toBeTruthy();
    expect(screen.queryByLabelText('Upload a file')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Check again' }));
    expect(await screen.findByLabelText('Upload a file')).toBeTruthy();
    expect(axios.post).not.toHaveBeenCalled();
});
it('labels editable converted content as Note text', async () => {
    vi.mocked(axios.get).mockResolvedValue({data:{status:'ready',message:'Document import is ready.'}});
    vi.mocked(axios.post).mockResolvedValue({data:{id:'fixture',filename:'Synthetic.txt',status:'ready',kind:'text',markdown:'Synthetic note text',warnings:[],refusal:null}});
    render(<UploadPreview folders={['General']} onAccepted={()=>{}}/>);
    fireEvent.change(await screen.findByLabelText('Upload a file'),{target:{files:[new File(['Synthetic note text'],'Synthetic.txt',{type:'text/plain'})]}});
    expect((await screen.findByLabelText('Note text') as HTMLTextAreaElement).value).toBe('Synthetic note text');
    expect(screen.queryByLabelText('Converted Markdown')).toBeNull();
});
