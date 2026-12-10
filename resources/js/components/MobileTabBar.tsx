import { usePage } from '@inertiajs/react';
import { Link } from '@/components/ui/Link';
import { Heart, Home, LayoutDashboard, Package, Plus, Store } from 'lucide-react';
import { t } from '@/lib/i18n';
import { stripLocale } from '@/lib/locale';
import { routes } from '@/routes';
import type { SharedProps } from '@/types';

/**
 * Нижняя навигация на телефоне.
 *
 * Показывается на всех страницах, а не только в кабинете: на узком
 * экране верхнее меню спрятано в бургер, и без нижней панели любое
 * перемещение по сайту начинается с двух нажатий.
 *
 * Пять пунктов — предел, при котором подписи ещё читаются на 320 px.
 *
 * Пока маркетплейс открыт (общий проп market), он стоит в центре —
 * приподнятой круглой кнопкой с эмблемой SavdEx Market, а «Избранное»
 * уходит в меню ☰ (оно там есть): иначе пунктов стало бы шесть.
 */
const items = (market: boolean) => [
    { href: routes.home, label: t('tabbar.home'), icon: Home, exact: true },
    { href: routes.catalog, label: t('tabbar.listings'), icon: Package },
    ...(market ? [{ href: routes.market, label: t('tabbar.market'), icon: Store, market: true }] : []),
    { href: routes.listingCreate, label: t('tabbar.create'), icon: Plus },
    ...(market ? [] : [{ href: routes.favorites, label: t('tabbar.favorites'), icon: Heart }]),
    { href: routes.cabinet, label: t('tabbar.cabinet'), icon: LayoutDashboard, exact: true },
];

export function MobileTabBar() {
    const { auth, market, marketDemo } = usePage<SharedProps>().props;
    /*
     * Язык из адреса убирается: пути в routes.* записаны без него,
     * и на узбекской версии ни один пункт не подсвечивался бы.
     */
    const path = stripLocale(typeof window !== 'undefined' ? window.location.pathname : '/');
    const authed = Boolean(auth?.user);

    const isActive = (href: string, exact?: boolean) => (exact ? path === href : path.startsWith(href));

    return (
        <nav className="tabbar" aria-label={t('nav.main')}>
            {items(market === true)
                // Избранное — только вошедшим: гостю сердечко не даёт
                // ничего, кроме лишнего шага через страницу входа
                .filter(({ href }) => authed || href !== routes.favorites)
                .map(({ href, label, icon: Icon, exact, market: isMarket }) =>
                    isMarket ? (
                        // Маркетплейс открыт и гостю — без входа
                        <Link key={href} href={href} className="tabbar-market">
                            <span className="tabbar-market__mark" aria-hidden>
                                <Icon className="size-6" />
                                {marketDemo && <i>{t('nav.market_demo')}</i>}
                            </span>
                            {label}
                        </Link>
                    ) : (
                        <Link
                            key={href}
                            // Гостя ведём на вход: страница всё равно потребует
                            // авторизации, а лишний редирект выглядит как сбой
                            href={authed || href === routes.home || href === routes.catalog ? href : routes.login}
                            aria-current={isActive(href, exact) ? 'page' : undefined}
                        >
                            <Icon aria-hidden className="size-5" />
                            {label}
                        </Link>
                    ),
                )}
        </nav>
    );
}
