// @vitest-environment jsdom
import {render} from '@testing-library/react';
import {expect,it} from 'vitest';
import {NAV} from './nav';
it('uses a monochrome mascot outline with the shared icon geometry',()=>{
 const Icon=NAV.flatMap(group=>group.items).find(item=>item.path==='/ava-bot')!.icon;
 const {container}=render(<Icon aria-hidden="true"/>);const svg=container.querySelector('svg')!;
 expect(svg).not.toBeNull();expect(svg.getAttribute('stroke')).toBe('currentColor');expect(svg.getAttribute('fill')).toBe('none');expect(svg.getAttribute('stroke-width')).toBe('2');expect(svg.getAttribute('width')).toBe('16');expect(container.querySelector('img')).toBeNull();
});
