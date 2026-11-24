import {expect,it} from 'vitest';
import {settingsSaveResult} from './settingsSaveResult';
it('preserves request revision IDs and per-service apply advice',()=>{
    const result=settingsSaveResult({save_receipt:{revisions:[
        {rev:17,target:'yaml',group_id:'example',apply_plan:{steps:[{service:'engine',method:'hot_reload'}]}},
        {rev:18,target:'env',group_id:'example',apply_plan:{steps:[{service:'admin_ui',method:'recreate'}]}},
    ]}});
    expect(result.revisions?.map(row=>row.rev)).toEqual([17,18]);
    expect(result.applyPlan?.steps.map(step=>step.kind)).toEqual(['hot_reload','restart']);
    expect(settingsSaveResult({save_receipt:{history:'unavailable'}}).history).toBe('unavailable');
});
