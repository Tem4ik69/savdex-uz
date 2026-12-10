import { usePage } from '@inertiajs/react';
import type { SharedProps } from '@/types';

/**
 * Маркетплейс на этом сервере — бета (общий проп marketPreview, боевой до
 * запуска): только просмотр каталога и товаров. Корзины, избранного,
 * заказов и кабинета продавца нет — их адреса на сервере закрыты.
 */
export function useMarketPreview(): boolean {
    return usePage<SharedProps>().props.marketPreview === true;
}
