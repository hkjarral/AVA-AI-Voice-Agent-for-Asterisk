/** Reply languages offered in the UI: code → native name. */
export const LANGUAGES: readonly (readonly [string, string])[] = [
    ['en', 'English'], ['es', 'Español'], ['fr', 'Français'], ['de', 'Deutsch'], ['it', 'Italiano'], ['pt', 'Português'],
    ['nl', 'Nederlands'], ['sv', 'Svenska'], ['da', 'Dansk'], ['no', 'Norsk'], ['fi', 'Suomi'], ['pl', 'Polski'],
    ['cs', 'Čeština'], ['ro', 'Română'], ['hu', 'Magyar'], ['el', 'Ελληνικά'], ['tr', 'Türkçe'], ['ru', 'Русский'],
    ['uk', 'Українська'], ['ar', 'العربية'], ['he', 'עברית'], ['fa', 'فارسی'], ['hi', 'हिन्दी'], ['ur', 'اردو'],
    ['bn', 'বাংলা'], ['pa', 'ਪੰਜਾਬੀ'], ['ta', 'தமிழ்'], ['zh', '中文'], ['ja', '日本語'], ['ko', '한국어'],
    ['vi', 'Tiếng Việt'], ['th', 'ไทย'], ['id', 'Bahasa Indonesia'], ['ms', 'Bahasa Melayu'], ['tl', 'Tagalog'], ['sw', 'Kiswahili'],
];
const NAMES = new Map(LANGUAGES);

/** Native name for a code such as `pt` or `pt-BR`; unknown values are shown as given. */
export function languageName(value: string | null | undefined): string {
    const text = (value ?? '').trim();
    if (!text) return '';
    return NAMES.get(text.toLowerCase()) ?? NAMES.get(text.toLowerCase().split(/[-_]/)[0]) ?? text;
}
export const isLanguage = (value: unknown): value is string => typeof value === 'string' && NAMES.has(value);
