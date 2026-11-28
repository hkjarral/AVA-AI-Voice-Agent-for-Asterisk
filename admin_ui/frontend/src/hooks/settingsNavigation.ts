type Draft = {pending: () => boolean; writing: () => boolean; preservesSectionNavigation?: boolean};
const active = new Map<symbol, Draft>();
const listeners = new Set<() => void>();
const publish = () => { for (const change of listeners) change(); };
export function subscribeSettingsForms(change: () => void) {
    listeners.add(change);
    return () => { listeners.delete(change); };
}
export function hasSettingsForm() { return active.size > 0; }
export function registerSettingsDraft(key: symbol, draft: Draft) {
    active.set(key, draft);
    publish();
    return () => { active.delete(key); publish(); };
}
export function hasPendingSettings() { return Array.from(active.values()).some(draft => draft.pending()); }
export function hasActiveSave() { return Array.from(active.values()).some(draft => draft.writing()); }

export function preservesPendingSections() {
    return Array.from(active.values()).filter(draft => draft.pending()).every(draft => draft.preservesSectionNavigation === true);
}
