import {expect, it} from 'vitest';
import {canVisitPage} from './pageAccess';
it.each([
    {isAdmin:true,capabilities:[]},
    {isAdmin:false,capabilities:['config.read']},
    {isAdmin:false,capabilities:[]},
    {isAdmin:false,capabilities:['calls.read']},
])('preserves legacy Asterisk access on Setup for %j', access => {
    expect(canVisitPage('/setup',access)).toBe(canVisitPage('/asterisk',access));
    expect(canVisitPage('/setup',access)).toBe(access.isAdmin || access.capabilities.includes('config.read'));
});
