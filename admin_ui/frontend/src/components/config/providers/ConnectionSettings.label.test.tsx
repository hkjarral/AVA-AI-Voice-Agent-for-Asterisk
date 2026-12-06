// @vitest-environment jsdom
import {render,screen} from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import {expect,it} from 'vitest';
import {ConnectionSettings} from '../ConnectionSettings';
it('preserves the default credential action label and accepts a page label',()=>{const result=render(<ConnectionSettings kind="providers"/>);expect(screen.getByRole('button',{name:'Manage provider API keys'})).toBeVisible();result.rerender(<ConnectionSettings kind="providers" buttonLabel="Manage API keys"/>);expect(screen.getByRole('button',{name:'Manage API keys'})).toBeVisible();result.rerender(<ConnectionSettings kind="asterisk"/>);expect(screen.getByRole('button',{name:'Edit ARI connection'})).toBeVisible();});
