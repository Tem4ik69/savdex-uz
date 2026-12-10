import { Check, Store } from 'lucide-react';
import { Link } from '@/components/ui/Link';
import { PublicLayout } from '@/layouts/PublicLayout';
import { lang } from '@/market/lang';
import { soonText } from '@/market/text/soon';
import { routes } from '@/routes';

/**
 * «Маркетплейс скоро откроется» (Тимур, 09.12): сюда ведёт «Маркетплейс
 * beta» из шапки на боевом. Ниже — «Посмотреть, как будет выглядеть»:
 * главная маркетплейса в бете — только просмотр настоящих товаров, без
 * демо, корзины, заказов и кабинетов (savdex/web/shared.py, market_preview).
 */
export default function MarketSoon() {
    const L = lang(soonText);

    return (
        <PublicLayout title={L.title}>
            <section className="mk-soon">
                <div className="mk-soon__card">
                    <span className="mk-soon__icon" aria-hidden>
                        <Store size={30} />
                    </span>
                    <span className="mk-soon__badge">{L.badge}</span>
                    <h1>{L.heading}</h1>
                    <p className="mk-soon__lead">{L.lead}</p>
                    <ul className="mk-soon__points">
                        {L.points.map((point) => (
                            <li key={point}>
                                <Check size={18} aria-hidden /> {point}
                            </li>
                        ))}
                    </ul>
                    <div className="mk-soon__actions">
                        <Link href={routes.market} className="mk-btn">
                            {L.preview}
                        </Link>
                        <small>{L.previewNote}</small>
                    </div>
                    <Link href={routes.home} className="mk-soon__back">
                        {L.back}
                    </Link>
                </div>
            </section>
        </PublicLayout>
    );
}
