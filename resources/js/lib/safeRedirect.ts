/**
 * Переход по адресу из ответа сервера (проверка 16.12, №16).
 *
 * Адрес оплаты, входа OneID или страницы входа приходит в JSON. Если
 * когда-нибудь в него попадёт чужое значение, `javascript:` или `data:`
 * выполнились бы на нашей странице, а `http:` увёл бы человека без
 * шифрования. Поэтому пускаем только:
 * - путь этого сайта: «/…», но не «//…» (это уже другой хост);
 * - полный адрес по `https:`;
 * - полный адрес этого же сайта (у разработчика сайт бывает на `http:`).
 */

/** Адрес, по которому можно уйти, — или null. */
export function safeRedirect(value: unknown): string | null {
    if (typeof value !== 'string') return null;

    const text = value.trim();

    // Управляющие символы и обратная косая черта: браузер «чинит» их по-своему
    // (`/\evil.example` — это уже другой хост)
    if (text === '' || /[\u0000-\u001f\u007f\\]/.test(text)) return null;

    if (text.startsWith('/')) return text.startsWith('//') ? null : text;

    let url: URL;

    try {
        url = new URL(text);
    } catch {
        return null;
    }

    if (url.protocol === 'https:') return url.href;

    if (typeof window !== 'undefined' && url.origin === window.location.origin) return url.href;

    return null;
}

/**
 * Уйти по адресу из ответа сервера. Адрес не прошёл проверку — по
 * запасному (свой путь), а без него — никуда: false.
 */
export function assignSafe(value: unknown, fallback?: string): boolean {
    const target = safeRedirect(value) ?? (fallback !== undefined ? safeRedirect(fallback) : null);

    if (target === null) return false;

    window.location.assign(target);

    return true;
}
