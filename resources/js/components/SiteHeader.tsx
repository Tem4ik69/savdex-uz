import { router, usePage } from '@inertiajs/react';
import { LangSwitcher } from '@/components/LangSwitcher';
import { Link } from '@/components/ui/Link';
import {
    FileUser,
    Building2,
    ChevronDown,
    CircleUserRound,
    Heart,
    LayoutDashboard,
    LayoutGrid,
    LogOut,
    Megaphone,
    Menu,
    MessageSquareText,
    PlusCircle,
    Search,
    Settings,
    Shield,
    Store,
    User,
    Wallet,
    X,
    type LucideIcon,
} from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useBrandLogo } from '@/lib/brand';
import { cn } from '@/lib/cn';
import { stripLocale } from '@/lib/locale';
import { t } from '@/lib/i18n';
import { servicePages } from '@/lib/serviceSections';
import { useDismiss } from '@/lib/useDismiss';
import { PARTNER_TIERS, TIER_LOOK } from '@/lib/partnerTiers';
import { markRead } from '@/lib/notifications';
import { routes } from '@/routes';
import type { SharedProps } from '@/types';

/**
 * Шапка сайта — один компонент на все страницы.
 *
 * Три яруса, как в макете новой витрины: жёлтая полоса тестового
 * режима, основная строка с логотипом, поиском и действиями,
 * и лента разделов. Состав задан один раз — рассинхрон невозможен.
 */

interface MenuItem {
    href: string;
    label: string;
    /** Подразделы — всплывают столбиком при наведении */
    children?: { href: string; label: string; tier?: keyof typeof TIER_LOOK; Icon?: LucideIcon }[];
    /** Пункт с query-строкой активен только при точном совпадении её части. */
    match?: (path: string, search: string) => boolean;
    /** Выделенный пункт — кнопкой со значком (маркетплейс) */
    accent?: boolean;
}

/**
 * Лента разделов.
 *
 * Собирается функцией, а не константой модуля: подписи берутся из
 * словаря, а он приходит с сервером. Константа вычислилась бы один
 * раз при загрузке файла — до того, как словарь установлен.
 *
 * «Запросы» — каталог с фильтром по типу «спрос»: запрос
 * на закупку и есть RFQ, отдельной сущности для него не нужно.
 * Тендеры живут там же, соседней вкладкой фильтра: закупка внешнего
 * заказчика — тот же запрос, и отдельный пункт в ленте разделов
 * заставлял искать её дважды.
 */
function menu(market: boolean, preview: boolean): MenuItem[] {
    const rfq = `${routes.catalog}?type=demand`;

    return [
        // Маркетплейс — первым: на видном месте (ТЗ 18.11). Кнопкой, а не
        // ссылкой в ряд — чтобы его заметили (Максуд, 07.12). Пока он не
        // запущен, на боевом — бета (marketPreview): «Маркетплейс beta»
        // ведёт на «Скоро откроется» (Тимур, 09.12)
        ...(market || preview ? [{ href: market ? routes.market : routes.marketSoon, label: t('nav.market'), accent: true }] : []),
        { href: routes.companies, label: t('nav.companies') },
        {
            href: routes.catalog,
            label: t('nav.products'),
            match: (path, search) =>
                path.startsWith(routes.catalog)
                && !search.includes('type=demand')
                && !search.includes('type=tender'),
        },
        {
            href: rfq,
            label: t('nav.rfq'),
            match: (path, search) =>
                path.startsWith(routes.catalog)
                && (search.includes('type=demand') || search.includes('type=tender')),
        },
        {
            href: routes.itTasks,
            label: t('nav.it_services'),
            // Резюме — пункт HR-услуг внутри «Доп. услуг», своей вкладки нет;
            // страницы направлений — тоже часть раздела
            match: (path) =>
                path.startsWith(routes.itTasks) || path.startsWith('/resume') || path.startsWith('/services/'),
            // Направления — каждое со своей страницей; последним — общая лента.
            // У ленты тоже значок: без него она выпадала из столбика
            // и читалась подписью, а не пунктом меню
            children: [
                ...servicePages().map(({ href, label, Icon }) => ({ href, label, Icon })),
                { href: routes.itTasks, label: t('service_pages.menu_all'), Icon: LayoutGrid },
            ],
        },
        {
            href: routes.partners,
            label: t('nav.partners'),
            children: PARTNER_TIERS.map((tier) => ({
                href: routes.partnersTier(tier),
                label: t(`partners.tiers.${tier}.title`),
                tier,
            })),
        },
        { href: routes.news, label: t('nav.news') },
        { href: routes.pricing, label: t('nav.pricing') },
        { href: routes.about, label: t('nav.about_us') },
    ];
}

/**
 * Пункт ленты разделов со всплывающим списком подразделов («Партнёры»).
 *
 * Список открывается при наведении и при фокусе с клавиатуры, стоит
 * столбиком под пунктом. Рисуется порталом в body с позицией по пункту:
 * лента разделов прокручивается по горизонтали (overflow-x) и обрезала
 * бы вложенное окошко, а размытие фона шапки сбивало бы fixed-позицию.
 * Сам пункт остаётся ссылкой — нажатие ведёт на страницу раздела.
 */
function NavDropdown({ item, active }: { item: MenuItem; active: boolean }) {
    const anchor = useRef<HTMLSpanElement>(null);
    const closeTimer = useRef<number | undefined>(undefined);
    const [pos, setPos] = useState<{ top: number; left: number } | null>(null);

    const open = () => {
        window.clearTimeout(closeTimer.current);
        const r = anchor.current?.getBoundingClientRect();
        if (r) setPos({ top: r.bottom + 4, left: r.left });
    };

    // Небольшая задержка: мышь успевает дойти от пункта до окошка
    const close = () => {
        window.clearTimeout(closeTimer.current);
        closeTimer.current = window.setTimeout(() => setPos(null), 150);
    };

    // Прокрутка страницы или ленты уводит пункт — окошко закрывается
    useEffect(() => {
        if (pos === null) return;

        const hide = () => setPos(null);
        window.addEventListener('scroll', hide, { passive: true, capture: true });
        window.addEventListener('resize', hide);

        return () => {
            window.removeEventListener('scroll', hide, { capture: true });
            window.removeEventListener('resize', hide);
        };
    }, [pos]);

    useEffect(() => () => window.clearTimeout(closeTimer.current), []);

    const menuId = `subnav-menu-${item.href.replace(/\W/g, '')}`;

    return (
        <span
            ref={anchor}
            className="subnav-dd"
            onMouseEnter={open}
            onMouseLeave={close}
            onFocus={open}
            onBlur={(e) => {
                if (!e.currentTarget.contains(e.relatedTarget as Node | null)) close();
            }}
            onKeyDown={(e) => e.key === 'Escape' && setPos(null)}
        >
            <Link
                href={item.href}
                aria-current={active ? 'page' : undefined}
                aria-haspopup="true"
                aria-expanded={pos !== null}
                aria-controls={menuId}
            >
                {item.label}
            </Link>
            {pos !== null &&
                createPortal(
                    <div
                        id={menuId}
                        className="subnav-dd-menu"
                        style={{ top: pos.top, left: pos.left }}
                        onMouseEnter={open}
                        onMouseLeave={close}
                        onFocus={open}
                        onBlur={close}
                    >
                        {item.children?.map((child) => {
                            const look = child.tier ? TIER_LOOK[child.tier] : null;
                            const Icon = look?.[0];

                            return (
                                <Link key={child.href} href={child.href} onClick={() => setPos(null)}>
                                    {Icon && (
                                        <span className={cn('stat-ico', look[1])}>
                                            <Icon aria-hidden className="size-4" />
                                        </span>
                                    )}
                                    {/* Направления «Доп. услуг» — со своей иконкой */}
                                    {!Icon && child.Icon && (
                                        <span className="stat-ico stat-ico-blue">
                                            <child.Icon aria-hidden className="size-4" />
                                        </span>
                                    )}
                                    {child.label}
                                </Link>
                            );
                        })}
                    </div>,
                    document.body,
                )}
        </span>
    );
}

/**
 * Выбор раздела в строке поиска — свой выпадающий список, а не
 * нативный <select>.
 *
 * Нативный список рисует операционная система, и в фирменный стиль
 * его не привести. Здесь та же разметка, что у переключателя языка
 * (.dropdown-menu / .dropdown-item): скруглённое меню, ховеры,
 * подсветка выбранного, закрытие по клику снаружи и Escape.
 */
function CategoryPicker({
    categories,
    value,
    onChange,
    idPrefix,
}: {
    categories: NonNullable<SharedProps['navCategories']>;
    value: string;
    onChange: (v: string) => void;
    idPrefix: string;
}) {
    const [open, setOpen] = useState(false);
    const ref = useDismiss(() => setOpen(false));
    const current = categories.find((c) => String(c.id) === value);

    function pick(v: string) {
        onChange(v);
        setOpen(false);
    }

    return (
        <div className="dropdown hd-search-cat" ref={ref}>
            <button
                type="button"
                id={`${idPrefix}-cat`}
                className="hd-cat-btn"
                aria-haspopup="listbox"
                aria-expanded={open}
                aria-label={t('catalog.category')}
                onClick={(e) => {
                    e.stopPropagation();
                    setOpen((v) => !v);
                }}
            >
                <span>{current ? current.name : t('header.all_categories')}</span>
                <ChevronDown aria-hidden className="size-4" />
            </button>

            <div className={cn('dropdown-menu', open && 'open')} role="listbox" aria-label={t('catalog.category')}>
                <button
                    type="button"
                    role="option"
                    aria-selected={value === ''}
                    className="dropdown-item"
                    onClick={() => pick('')}
                >
                    {t('header.all_categories')}
                </button>
                {categories.map((c) => (
                    <button
                        key={c.id}
                        type="button"
                        role="option"
                        aria-selected={value === String(c.id)}
                        className="dropdown-item"
                        onClick={() => pick(String(c.id))}
                    >
                        {c.name}
                    </button>
                ))}
            </div>
        </div>
    );
}

/**
 * Поиск в шапке: запрос + раздел каталога + кнопка.
 *
 * Отправляет в каталог обычным GET через Inertia — тот же адрес
 * можно скопировать из строки браузера и переслать.
 */
function HeaderSearch({
    categories,
    idPrefix,
}: {
    categories: NonNullable<SharedProps['navCategories']>;
    /** Форма рендерится дважды (десктоп и телефон) — id обязаны различаться. */
    idPrefix: string;
}) {
    const [q, setQ] = useState('');
    const [category, setCategory] = useState('');

    function submit(e: React.FormEvent) {
        e.preventDefault();

        const params: Record<string, string | number> = {};
        if (q.trim() !== '') params.q = q.trim();
        if (category !== '') params.category = Number(category);

        router.get(routes.catalog, params);
    }

    return (
        <form className="hd-search" role="search" onSubmit={submit}>
            <span className="hd-search-ico" aria-hidden>
                <Search className="size-4" />
            </span>
            <label htmlFor={`${idPrefix}-q`} className="sr-only">
                {t('header.search_label')}
            </label>
            <input
                id={`${idPrefix}-q`}
                type="search"
                placeholder={t('header.search_placeholder')}
                value={q}
                onChange={(e) => setQ(e.target.value)}
            />

            <CategoryPicker
                categories={categories}
                value={category}
                onChange={setCategory}
                idPrefix={idPrefix}
            />

            <button type="submit">
                <Search aria-hidden className="size-4" />
                <span className="hide-mobile">{t('header.search_button')}</span>
            </button>
        </form>
    );
}

/**
 * Сколько контактов можно открыть прямо сейчас.
 *
 * Одна цифра, а не «кредиты»: расходуется сначала месячный лимит
 * тарифа и лишь потом купленные кредиты, поэтому человека интересует
 * сумма — «сколько я могу открыть». Раскладка вынесена в подсказку.
 */
function ContactsLeft({ wallet }: { wallet: SharedProps['contactsLeft'] }) {
    if (!wallet) return null;

    const unlimited = wallet.total === null;
    const empty = !unlimited && wallet.total === 0;

    const hint = unlimited
        ? t('header.unlimited')
        : [
              wallet.resets_at
                  ? t('header.plan_left_until', { count: wallet.plan_left ?? 0, date: wallet.resets_at })
                  : t('header.plan_left', { count: wallet.plan_left ?? 0 }),
              t('header.credits_bought', { count: wallet.credits }),
          ].join(' + ');

    return (
        <Link
            href={routes.cabinetBilling}
            className="hd-action hd-action--wallet"
            title={t('header.contacts_title', { hint })}
        >
            {/* Числа над кошельком нет: значок с цифрой читался как
                непрочитанное уведомление, которое не гаснет. Остаток —
                в подсказке при наведении, пустой кошелёк — подписью
                «Пополнить» */}
            <Wallet aria-hidden />
            {/* Подпись одна на все состояния — «Контакты», как
                «Избранное» и «Сообщения» рядом. Число стоит в значке
                над ней, и склонять его словом («3 контакта») значит
                говорить одно и то же дважды, да ещё и строчными
                посреди строки заголовков. Пустой кошелёк —
                исключение: там подпись зовёт пополнить. */}
            <span>{empty ? t('header.topup') : t('header.contacts')}</span>
        </Link>
    );
}

/**
 * Сообщения площадки — колокольчик в облике мессенджера.
 *
 * Показывает пять последних и число непрочитанных. Полный список —
 * отдельной страницей: выпадающий блок на сорок записей превращается
 * в собственную страницу внутри шапки.
 */
function MessagesMenu({ data }: { data: NonNullable<SharedProps['bell']> }) {
    const [open, setOpen] = useState(false);
    // Список, каким он был при открытии: непрочитанные в нём остаются
    // выделенными, хотя на сервере уже отмечены прочитанными
    const [shown, setShown] = useState<typeof data.latest | null>(null);
    const ref = useDismiss(() => {
        setOpen(false);
        setShown(null);
    });

    /**
     * Открыть список — значит посмотреть уведомления: красное число
     * гаснет сразу, а на сервере всё отмечается прочитанным тихо, без
     * всплывающего «Все уведомления прочитаны».
     */
    const toggle = () => {
        if (open) {
            setOpen(false);
            setShown(null);

            return;
        }

        setOpen(true);

        if (data.unread > 0) {
            setShown(data.latest);
            router.post(
                routes.notificationsReadAll,
                { silent: '1' },
                { preserveScroll: true, preserveState: true, only: ['bell'] },
            );
        }
    };

    const items = shown ?? data.latest;
    const unread = shown ? 0 : data.unread;

    return (
        <div className="dropdown" ref={ref} data-dropdown-keep>
            <button
                className="hd-action"
                aria-label={
                    unread > 0 ? t('header.notifications_unread', { count: unread }) : t('header.messages')
                }
                aria-expanded={open}
                onClick={(e) => {
                    e.stopPropagation();
                    toggle();
                }}
            >
                <MessageSquareText aria-hidden />
                {unread > 0 && <span className="hd-badge">{unread > 99 ? '99+' : unread}</span>}
                <span>{t('header.messages')}</span>
            </button>

            <div className={cn('dropdown-menu dropdown-menu-wide', open && 'open')} role="menu">
                <div className="dropdown-head row-between">
                    <b>{t('header.notifications')}</b>
                    {unread > 0 && (
                        <button
                            className="t-caption"
                            onClick={() => {
                                setOpen(false);
                                setShown(null);
                                router.post(routes.notificationsReadAll, {}, { preserveScroll: true });
                            }}
                        >
                            {t('header.mark_all')}
                        </button>
                    )}
                </div>

                {items.length === 0 ? (
                    <p className="t-sm muted" style={{ padding: '12px 12px 14px' }}>
                        {t('header.notifications_empty')}
                    </p>
                ) : (
                    items.map((n) => {
                        const body = (
                            <>
                                <span className={cn('notif-mark', `tone-${n.tone}`)} aria-hidden />
                                <span style={{ minWidth: 0 }}>
                                    <span className="notif-title">{n.title}</span>
                                    <span className="t-caption muted">{n.ago}</span>
                                </span>
                            </>
                        );
                        const close = () => {
                            setOpen(false);
                            setShown(null);
                        };

                        // Внешняя ссылка рассылки — в новой вкладке, прочитанным
                        // отмечаем запросом рядом (lib/notifications)
                        return n.external ? (
                            <a
                                key={n.id}
                                href={n.external}
                                target="_blank"
                                rel="noopener noreferrer"
                                className={cn('dropdown-item notif-item', !n.read && 'is-unread')}
                                role="menuitem"
                                onClick={() => {
                                    close();
                                    markRead(n.id, n.read);
                                }}
                            >
                                {body}
                            </a>
                        ) : (
                            <Link
                                key={n.id}
                                href={routes.notificationRead(n.id)}
                                method="post"
                                as="button"
                                className={cn('dropdown-item notif-item', !n.read && 'is-unread')}
                                role="menuitem"
                                onClick={close}
                            >
                                {body}
                            </Link>
                        );
                    })
                )}

                <Link
                    href={routes.notifications}
                    className="dropdown-item dropdown-all"
                    onClick={() => {
                        setOpen(false);
                        setShown(null);
                    }}
                >
                    {t('header.notifications_all')}
                </Link>
            </div>
        </div>
    );
}

/**
 * Меню вошедшего пользователя.
 *
 * Появилось после того, как выяснилось, что выйти из аккаунта было
 * невозможно ни с одной страницы: кнопки выхода не существовало нигде.
 */
/**
 * Короткое имя для кнопки в шапке: первое слово названия, но не форма
 * собственности — у «ООО «Стройбаза»» на кнопке было одно «ООО», и все
 * компании выглядели одинаково.
 */
const LEGAL_FORMS = /^(ооо|оао|зао|пао|ао|ип|чп|мчж|mchj|mchj\.|aj|xk|llc|ltd|ooo|ip|чк)\.?$/i;

function shortName(full: string): string {
    const words = full
        .replace(/[«»"'“”„]/g, ' ')
        .split(/\s+/)
        .filter(Boolean);
    const meaningful = words.filter((w) => !LEGAL_FORMS.test(w));

    return (meaningful[0] ?? words[0] ?? '').trim();
}

function UserMenu({
    name,
    email,
    verified,
    isAdmin,
    company,
}: {
    name: string;
    email: string;
    verified: boolean;
    isAdmin: boolean;
    company: { name: string; logo: string | null; initials: string; person?: boolean } | null;
}) {
    const [open, setOpen] = useState(false);
    const ref = useDismiss(() => setOpen(false));

    /*
     * В шапке — компания, а не сотрудник: на площадке действуют
     * компании, и «ООО Стройбаза» узнаётся, а «Анастасия» — нет.
     * Пока компании нет, кнопка живёт на имени человека.
     */
    const short = shortName(company?.name ?? name) || name;
    const initials = company
        ? company.initials
        : name
              .split(/\s+/)
              .filter(Boolean)
              .slice(0, 2)
              .map((w) => w[0])
              .join('')
              .toUpperCase();

    return (
        <div className="dropdown user-menu" ref={ref}>
            <button
                className="user-menu-btn"
                aria-expanded={open}
                aria-haspopup="true"
                aria-label={t('header.user_menu', { name })}
                onClick={(e) => {
                    e.stopPropagation();
                    setOpen((v) => !v);
                }}
            >
                <span className="user-avatar" aria-hidden>
                    {company?.logo ? <img src={company.logo} alt="" /> : initials || '?'}
                </span>
                <span className="hide-mobile">{short}</span>
                <ChevronDown aria-hidden className="size-4 hide-mobile" />
            </button>

            <div className={cn('dropdown-menu dropdown-menu-wide', open && 'open')} role="menu">
                <div className="dropdown-head">
                    <b>{company?.name ?? name}</b>
                    {company && <span className="t-sm">{name}</span>}
                    <span className="t-caption muted">{email}</span>
                    {!verified && (
                        <span className="badge badge-warning" style={{ marginTop: 6, alignSelf: 'flex-start' }}>
                            {t('header.email_unverified')}
                        </span>
                    )}
                </div>

                {isAdmin && (
                    /* Обычная ссылка, а не Inertia: панель — отдельное
                       приложение, ей нужна полная загрузка страницы */
                    <a href="/admin" className="dropdown-item" role="menuitem">
                        <Shield aria-hidden className="size-4" /> {t('header.admin_panel')}
                    </a>
                )}
                <Link href={routes.cabinet} className="dropdown-item" role="menuitem" onClick={() => setOpen(false)}>
                    <LayoutDashboard aria-hidden className="size-4" /> {t('header.summary')}
                </Link>
                <Link
                    href={routes.cabinetListings}
                    className="dropdown-item"
                    role="menuitem"
                    onClick={() => setOpen(false)}
                >
                    <Megaphone aria-hidden className="size-4" /> {t('header.my_listings')}
                </Link>
                <Link
                    href={routes.cabinetResume}
                    className="dropdown-item"
                    role="menuitem"
                    onClick={() => setOpen(false)}
                >
                    <FileUser aria-hidden className="size-4" /> {t('cabinet.nav.resume')}
                </Link>
                <Link
                    href={routes.cabinetCompany}
                    className="dropdown-item"
                    role="menuitem"
                    onClick={() => setOpen(false)}
                >
                    {/* Физлицо и фрилансер — профиль человека, а не организации */}
                    {company?.person ? (
                        <>
                            <CircleUserRound aria-hidden className="size-4" /> {t('header.profile')}
                        </>
                    ) : (
                        <>
                            <Building2 aria-hidden className="size-4" /> {t('header.company')}
                        </>
                    )}
                </Link>
                <Link
                    href={routes.favorites}
                    className="dropdown-item"
                    role="menuitem"
                    onClick={() => setOpen(false)}
                >
                    <Heart aria-hidden className="size-4" /> {t('header.favorites')}
                </Link>
                <Link
                    href={routes.cabinetSettings}
                    className="dropdown-item"
                    role="menuitem"
                    onClick={() => setOpen(false)}
                >
                    <Settings aria-hidden className="size-4" /> {t('header.settings')}
                </Link>

                {/* Выход — POST, а не ссылка: GET-выход срабатывает от
                    предзагрузки браузером и от чужой картинки на странице */}
                <button
                    className="dropdown-item dropdown-item-danger"
                    role="menuitem"
                    onClick={() => {
                        setOpen(false);
                        router.post(routes.logout);
                    }}
                >
                    <LogOut aria-hidden className="size-4" /> {t('nav.logout')}
                </button>
            </div>
        </div>
    );
}

export function SiteHeader() {
    const props = usePage<SharedProps>().props as SharedProps & { url?: string };
    const { auth, bell, contactsLeft, favorites, navCategories, url } = props;
    /*
     * Страница ошибки (404, 419) рендерится без общих пропсов:
     * посредник Inertia не запускается, когда маршрут не совпал.
     * Каждый общий проп обязан переживать undefined — иначе вместо
     * задизайненной страницы ошибки будет белый экран.
     */
    const locale = props.locale ?? 'ru';
    const localeLinks = props.localeLinks ?? [];
    const brandLogo = useBrandLogo();
    const items = menu(props.market === true, props.marketPreview === true);
    /*
     * Язык из адреса убирается: пути в routes.* записаны без него,
     * и на узбекской версии активный пункт меню не подсвечивался бы.
     */
    const path = stripLocale(typeof window !== 'undefined' ? window.location.pathname : (url ?? '/'));
    const search = typeof window !== 'undefined' ? window.location.search : '';
    const [menuOpen, setMenuOpen] = useState(false);
    const headerRef = useRef<HTMLElement>(null);
    /*
     * Верхний край мобильного меню — под нижним краем шапки.
     * Высота шапки плавает: на телефоне к ней добавляется строка
     * поиска, — поэтому измеряем, а не зашиваем константу. Иначе
     * меню открывалось бы под шапкой и первый пункт был бы скрыт
     * и некликабелен.
     */
    const [menuTop, setMenuTop] = useState<number | undefined>(undefined);

    const authed = Boolean(auth?.user);
    const favCount = (favorites ?? []).length;
    const categories = navCategories ?? [];

    const isActive = (item: MenuItem) =>
        item.match
            ? item.match(path, search)
            : path.startsWith(item.href.split('?')[0]) && item.href !== '/';

    /*
     * Высота шапки уезжает в переменную --hd-h: к ней привязаны все
     * липкие колонки страниц (оглавление, фильтры каталога, боковое
     * меню кабинета) и отступ якорей. Зашитая константа 92px была
     * меньше реальной высоты, и шапка накрывала верх липкой карточки
     * вместе с первым пунктом. Высота плавает: на телефоне добавляется
     * строка поиска, на узких экранах пропадает лента разделов, —
     * поэтому наблюдатель, а не разовый замер.
     */
    useEffect(() => {
        const el = headerRef.current;

        if (!el) return;

        const apply = () => {
            document.documentElement.style.setProperty(
                '--hd-h',
                `${Math.round(el.getBoundingClientRect().height)}px`,
            );
        };

        apply();

        const observer = new ResizeObserver(apply);
        observer.observe(el);

        return () => observer.disconnect();
    }, []);

    // Прокрутка страницы под открытым меню сбивает с толку
    useEffect(() => {
        document.body.style.overflow = menuOpen ? 'hidden' : '';

        if (menuOpen && headerRef.current) {
            setMenuTop(Math.max(0, headerRef.current.getBoundingClientRect().bottom));
        }

        // Escape закрывает меню, как любое всплывающее окно
        const onKey = (e: KeyboardEvent) => e.key === 'Escape' && setMenuOpen(false);
        if (menuOpen) window.addEventListener('keydown', onKey);

        return () => {
            document.body.style.overflow = '';
            window.removeEventListener('keydown', onKey);
        };
    }, [menuOpen]);

    return (
        <>
            <header className="hd" ref={headerRef}>
                <div className="container">
                    <div className="hd-main">
                        <Link href={routes.home} className="hd-logo" aria-label={t('nav.home_link')}>
                            <img
                                src={brandLogo.src}
                                alt=""
                                aria-hidden
                                className={cn('logo-img', brandLogo.custom && 'logo-img--custom')}
                            />
                            <span className="hd-logo-word">
                                {/* translate="no": браузерные переводчики
                                    превращали бренд в «Сохранённый Экс» */}
                                <span className="hd-logo-name notranslate" translate="no">
                                    Savd<span>Ex</span>
                                </span>
                                <span className="hd-logo-sub">{t('header.tagline')}</span>
                            </span>
                        </Link>

                        <HeaderSearch categories={categories} idPrefix="hd" />

                        <LangSwitcher locale={locale} links={localeLinks} className="lang-switch" />

                        <div className="hd-actions">
                            {/* Избранное — только вошедшим: гостю сердечко
                                ничего не даёт, кроме лишнего клика в /login */}
                            {authed && (
                                <Link href={routes.favorites} className="hd-action" aria-label={t('header.favorites')}>
                                    <Heart aria-hidden />
                                    {favCount > 0 && <span className="hd-badge">{favCount > 99 ? '99+' : favCount}</span>}
                                    <span>{t('header.favorites')}</span>
                                </Link>
                            )}

                            {/* Сообщения — тоже только вошедшим: гостю ссылка
                                вела в /login и ничего не сообщала */}
                            {authed && bell && <MessagesMenu data={bell} />}

                            {authed && <ContactsLeft wallet={contactsLeft} />}
                        </div>

                        {authed ? (
                            <UserMenu
                                name={auth.user!.name}
                                email={auth.user!.email}
                                verified={auth.user!.email_verified}
                                isAdmin={auth.user!.is_admin}
                                company={
                                    auth.company
                                        ? {
                                              name: auth.company.name,
                                              logo: auth.company.logo,
                                              initials: auth.company.initials,
                                              person: auth.company.person,
                                          }
                                        : null
                                }
                            />
                        ) : (
                            <div className="hd-auth">
                                <Link href={routes.login} className="btn btn-secondary btn-sm nav-auth">
                                    {t('nav.login')}
                                </Link>
                                <Link href={routes.register} className="btn btn-primary btn-sm">
                                    {t('nav.register')}
                                </Link>
                            </div>
                        )}

                        <button
                            className="burger"
                            aria-label={menuOpen ? t('nav.close_menu') : t('nav.menu')}
                            aria-expanded={menuOpen}
                            aria-controls="mobile-menu"
                            onClick={() => setMenuOpen((v) => !v)}
                        >
                            {menuOpen ? <X aria-hidden className="size-6" /> : <Menu aria-hidden className="size-6" />}
                        </button>
                    </div>

                    {/* Поиск на телефоне — отдельной строкой под шапкой */}
                    <div className="hd-search-mobile">
                        <HeaderSearch categories={categories} idPrefix="hdm" />
                    </div>
                </div>

                <nav className="subnav" aria-label={t('nav.main')}>
                    <div className="container subnav-inner">
                        {items.map((item) =>
                            item.children ? (
                                <NavDropdown key={item.href} item={item} active={isActive(item)} />
                            ) : (
                                <Link
                                    key={item.href}
                                    href={item.href}
                                    aria-current={isActive(item) ? 'page' : undefined}
                                    className={item.accent ? 'subnav-market' : undefined}
                                >
                                    {item.accent && <Store aria-hidden />}
                                    {item.label}
                                    {item.accent && props.marketDemo === true && <span className="subnav-market__demo">{t('nav.market_demo')}</span>}
                                    {item.accent && props.marketPreview === true && <span className="subnav-market__demo">beta</span>}
                                </Link>
                            ),
                        )}
                        <Link href={authed ? routes.listingCreate : routes.register} className="subnav-post">
                            {t('nav.post_listing')} <PlusCircle aria-hidden />
                        </Link>
                    </div>
                </nav>
            </header>

            <nav
                className={cn('mobile-menu', menuOpen && 'open')}
                id="mobile-menu"
                aria-label={t('nav.mobile')}
                style={menuTop !== undefined ? { top: menuTop } : undefined}
            >
                <div className="mobile-menu-inner">
                    {items.map((item) => (
                        <div key={item.href} style={{ display: 'contents' }}>
                            <Link href={item.href} onClick={() => setMenuOpen(false)} className={item.accent ? 'mobile-market' : undefined}>
                                {item.accent && <Store aria-hidden className="size-5" />}
                                {item.label}
                                {item.accent && props.marketDemo === true && <span className="subnav-market__demo">{t('nav.market_demo')}</span>}
                                {item.accent && props.marketPreview === true && <span className="subnav-market__demo">beta</span>}
                            </Link>
                            {/* Подразделы на телефоне — отступом под пунктом:
                                наведения там нет, всплывать меню не может */}
                            {item.children?.map((child) => (
                                <Link
                                    key={child.href}
                                    href={child.href}
                                    className="mobile-sublink"
                                    onClick={() => setMenuOpen(false)}
                                >
                                    {child.label}
                                </Link>
                            ))}
                        </div>
                    ))}

                    {/* Избранное, сообщения, контакты и профиль переехали
                        сюда из шапки: на планшете и телефоне шесть значков
                        в строке не помещались рядом с логотипом и поиском.
                        Счётчики остаются на виду — ради них на значки
                        и смотрят. */}
                    {authed && (
                        <div className="mobile-account">
                            <Link href={routes.favorites} onClick={() => setMenuOpen(false)}>
                                <Heart aria-hidden className="size-5" />
                                {t('header.favorites')}
                                {favCount > 0 && <span className="mobile-count">{favCount > 99 ? '99+' : favCount}</span>}
                            </Link>

                            <Link href={routes.notifications} onClick={() => setMenuOpen(false)}>
                                <MessageSquareText aria-hidden className="size-5" />
                                {t('header.messages')}
                                {(bell?.unread ?? 0) > 0 && (
                                    <span className="mobile-count">{bell!.unread > 99 ? '99+' : bell!.unread}</span>
                                )}
                            </Link>

                            <Link href={routes.cabinetBilling} onClick={() => setMenuOpen(false)}>
                                <Wallet aria-hidden className="size-5" />
                                {/* В шапке подпись под значком считалась вместе
                                    с числом («3 контакта»), в меню число ушло
                                    в счётчик справа — строке нужна обычная
                                    подпись раздела */}
                                {t('tabbar.contacts')}
                                {contactsLeft && contactsLeft.total !== null && (
                                    <span className={cn('mobile-count', contactsLeft.total === 0 && 'is-zero')}>
                                        {contactsLeft.total}
                                    </span>
                                )}
                            </Link>

                            <Link href={routes.cabinet} onClick={() => setMenuOpen(false)}>
                                <User aria-hidden className="size-5" />
                                {auth.company?.name ?? auth.user!.name}
                            </Link>
                        </div>
                    )}

                    {!authed && (
                        <Link href={routes.login} onClick={() => setMenuOpen(false)}>
                            {t('nav.login')}
                        </Link>
                    )}

                    {!authed && (
                        <Link href={routes.register} onClick={() => setMenuOpen(false)}>
                            {t('nav.register')}
                        </Link>
                    )}

                    {authed && (
                        <button
                            className="mobile-logout"
                            onClick={() => {
                                setMenuOpen(false);
                                router.post(routes.logout);
                            }}
                        >
                            <LogOut aria-hidden className="size-5" /> {t('nav.logout')}
                        </button>
                    )}

                    <div className="mobile-menu-foot">
                        <Link
                            href={authed ? routes.listingCreate : routes.register}
                            className="btn btn-primary btn-lg btn-block"
                            onClick={() => setMenuOpen(false)}
                        >
                            {t('nav.post_listing')}
                        </Link>
                        <div className="mobile-lang">
                            <span className="t-sm muted">{t('nav.language_short')}</span>
                            {/* Ссылки, а не кнопки: язык — часть адреса,
                                и переход должен быть полным, чтобы вместе
                                со страницей приехал словарь нового языка */}
                            {localeLinks.map((l) => (
                                <a
                                    key={l.code}
                                    href={l.url}
                                    hrefLang={l.code}
                                    className={cn('chip', l.code === locale && 'chip-active')}
                                >
                                    {l.short}
                                </a>
                            ))}
                        </div>
                    </div>
                </div>
            </nav>
        </>
    );
}
