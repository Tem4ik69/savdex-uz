import type { PageProps as InertiaPageProps } from '@inertiajs/core';

export interface AuthUser {
    id: number;
    name: string;
    email: string;
    locale: string;
    email_verified: boolean;
    /** Код из письма пропущен при регистрации: всё открыто, но с меткой «Не подтверждено» */
    email_skipped?: boolean;
    /** Телефон подтверждён кодом из SMS (регистрация через Telnyx) */
    phone_verified?: boolean;
    must_change_password: boolean;
    is_admin: boolean;
}

export interface AuthCompany {
    /** Логотип для шапки; null — показываются инициалы */
    logo: string | null;
    initials: string;
    id: number;
    name: string;
    slug: string;
    verification_level: number;
    profile_completeness: number;
    /** Компания заблокирована модератором: витрина её не показывает */
    blocked: boolean;
    blocked_reason: string | null;
    /** Физлицо или фрилансер — профиль человека, а не организации. */
    person?: boolean;
    /** Владелец компании: контакты, документы, подписку и мини-сайт меняет только он */
    is_owner?: boolean;
}

/** Счётчики рядом с пунктами меню кабинета. */
export interface CabinetCounts {
    listings: number;
    contacts: number;
    incoming: number;
    reviews: number;
    /** Разговоры с непрочитанными сообщениями */
    chats: number;
}

export interface NotificationItem {
    id: number;
    type: string;
    tone: 'info' | 'success' | 'warning' | 'danger';
    title: string;
    /** Внешняя ссылка рассылки (http/https, не свой сайт) — открывается в новой вкладке */
    external: string | null;
    read: boolean;
    ago: string;
}

/**
 * Остаток на раскрытие контактов.
 *
 * plan_left и total равны null у безлимитного тарифа — это «без
 * ограничений», а не ноль.
 */
export interface WalletSummary {
    plan_left: number | null;
    credits: number;
    total: number | null;
    resets_at: string | null;
}

/**
 * Контакты поддержки и реквизиты оператора из настроек админки.
 * Пустая строка — настройка не заполнена: блок с ней не показывается.
 */
export interface SupportContacts {
    email: string;
    phone: string;
    /** Полная ссылка вида https://t.me/savdex_admin. */
    telegram: string;
    legal_name: string;
    legal_tin: string;
}

export interface AnalyticsEvent {
    name: string;
    params: Record<string, string | number | boolean | null>;
}

export interface AnalyticsProps {
    id: string;
    /** Код тарифа компании; null — гость или без компании */
    plan: string | null;
    events: AnalyticsEvent[];
}

export interface SharedProps extends InertiaPageProps {
    auth: { user: AuthUser | null; company: AuthCompany | null };
    flash: { success?: string; error?: string; warning?: string };
    counts?: CabinetCounts;
    /** Колокольчик в шапке. Не notifications: так называется проп страницы уведомлений. */
    bell?: { unread: number; latest: NotificationItem[] } | null;
    /**
     * Счётчик контактов в шапке. null у гостя и без компании.
     *
     * Не wallet: так называются пропсы страниц биллинга и визитки,
     * и они перекрыли бы общий.
     */
    contactsLeft?: WalletSummary | null;
    /**
     * Избранные объявления — только id: сердечку на карточке нужно
     * знать одно — закрашивать себя или нет. У гостя список пуст.
     */
    favorites?: number[];
    /** Разделы каталога для выпадающего списка поиска в шапке. */
    navCategories?: { id: number; name: string }[];
    /** Контакты поддержки и реквизиты — правятся в админке. */
    support: SupportContacts;
    /** GA4 (ТЗ-03): id пуст — тега на странице нет; события подтвердил сервер. */
    analytics?: AnalyticsProps;
    /**
     * Адрес логотипа площадки — из настроек админки, раздел
     * «Оформление». Всегда заполнен: пустая настройка отдаёт знак
     * из репозитория.
     */
    brandLogo: string;
    /**
     * Технические работы: until — время окончания (UTC, ISO). Задаётся
     * в админке настройкой maintenance_until; null — работ нет.
     */
    maintenance?: { until: string } | null;
    /** Отзыв о площадке для экранов входа; есть только там и только если найден. */
    authReview?: { body: string; author: string; initials: string; rating: number } | null;
    locale: string;
    /** Адреса этой же страницы на других языках — для переключателя. */
    localeLinks: LocaleLink[];
    /** Язык по настройкам браузера, если он ещё не выбирался. */
    localeSuggest?: string | null;
    /** Маркетплейс открыт на этом сервере: на боевом до запуска — false, и пункта в шапке нет. */
    market?: boolean;
    /** Маркетплейс ещё демо (не на боевом) — полоса «Демо-версия» на его страницах */
    marketDemo?: boolean;
    /**
     * Бета на боевом до запуска: в шапке «Маркетплейс beta» ведёт на «Скоро
     * откроется»; каталог и товары — только просмотр, без корзины, заказов и
     * кабинетов.
     */
    marketPreview?: boolean;
    /**
     * Адреса маркетплейса (savdex/market/domain.py): base — начало адресов его
     * страниц здесь («» на его своём адресе, «/market» на основном), site —
     * основной сайт, market — адрес маркетплейса или null.
     */
    marketLinks?: { base: string; site: string | null; market: string | null };
    /**
     * Словарь интерфейса. Приходит только при полной загрузке
     * страницы — на переходах Inertia он у браузера уже есть.
     */
    translations?: Record<string, unknown> | null;
}

export interface LocaleLink {
    code: string;
    label: string;
    short: string;
    url: string;
}
