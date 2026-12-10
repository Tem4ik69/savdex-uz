import { usePage } from '@inertiajs/react';
import { useCallback, useState } from 'react';
import { api, ApiError, useApi } from '@/market/api';
import { notify } from '@/market/store';

/**
 * Можно ли показывать образец: сервер разрешает его пропсом samples только
 * на local, testing и staging (savdex/web/market.py, STAFF_SAMPLE_ENVS). На
 * боевом образца нет никогда: 404 там — ошибка, а не «адреса ещё нет»,
 * иначе сотрудник выдал бы настоящий заказ по коду из образца.
 */
export function useSamplesAllowed(): boolean {
    return usePage<{ samples?: boolean }>().props.samples === true;
}

/**
 * Данные экранов склада и пункта выдачи: настоящий адрес, а пока сервер
 * отвечает на него 404 (адреса ещё нет — контракт в staff/contract.ts) —
 * образец того же вида с пометкой sample, только там, где его разрешил
 * сервер (useSamplesAllowed). Кнопки в образце меняют только копию в
 * браузере: так экран можно пройти целиком до сервера.
 */
export interface StaffData<T> {
    data: T | null;
    /** Показан образец: адреса на сервере ещё нет */
    sample: boolean;
    loading: boolean;
    error: string | null;
    /** 403 — не сотрудник этого склада или пункта; 401 — нужен вход */
    status: number | null;
    /** Вошёл, но нужен код из Telegram — экран пункта (PointCode) */
    needCode: boolean;
    reload: () => void;
    /** Поправить образец в браузере (на настоящих данных — перечитать с сервера) */
    patch: (change: (current: T) => T) => void;
}

export function useStaffData<T>(path: string | null, sample: () => T): StaffData<T> {
    const loaded = useApi<T>(path);
    const samplesAllowed = useSamplesAllowed();
    const [local, setLocal] = useState<{ path: string | null; data: T } | null>(null);
    const isSample = samplesAllowed && loaded.status === 404;
    const data = isSample ? (local?.path === path ? local.data : sample()) : loaded.data;
    const reload = loaded.reload;

    const patch = useCallback(
        (change: (current: T) => T) => {
            if (!isSample) {
                reload();

                return;
            }

            setLocal((prev) => ({ path, data: change(prev?.path === path ? prev.data : sample()) }));
        },
        // sample — функция образца, своя у каждого экрана и не меняется
        // eslint-disable-next-line react-hooks/exhaustive-deps
        [isSample, path, reload],
    );

    return {
        data,
        sample: isSample,
        loading: loaded.loading,
        error: isSample ? null : loaded.error,
        status: isSample ? null : loaded.status,
        needCode: loaded.needCode,
        reload,
        patch,
    };
}

/** Что ещё сделать при отказе сервера (staffAction). */
export interface StaffActionOptions {
    /**
     * Текст вместо общего «не получилось», когда адреса на сервере ещё нет
     * (404 без JSON-сообщения): например, «шаг „собрано“ появится позже».
     */
    missing?: string;
    /** Отказ сервера целиком — например, перечитать заказ после 409 */
    failed?: (error: ApiError) => void;
}

/**
 * Действие сотрудника: POST на сервер; в образце — ничего не отправляем,
 * только сообщение (экран сам правит образец через patch). Возвращает ответ
 * сервера — {message, <изменённый объект>} (staff/contract.ts), 'sample' —
 * в образце, null — отказ (сообщение уже показано, ошибки полей — в errors).
 */
export async function staffAction<R = { message?: string }>(
    path: string,
    body: Record<string, unknown>,
    sample: boolean,
    sampleMessage: string,
    errors?: (fields: Record<string, string[]>) => void,
    options: StaffActionOptions = {},
): Promise<R | 'sample' | null> {
    if (sample) {
        notify(sampleMessage);

        return 'sample';
    }

    try {
        const result = await api<R & { message?: string }>(path, { body });

        if (result.message) notify(result.message);

        return result;
    } catch (failure) {
        if (failure instanceof ApiError) {
            // 404 без сообщения — адреса нет (страница ошибки), а не «номер не найден»
            const missing = failure.status === 404 && typeof failure.data.message !== 'string' ? options.missing : undefined;

            errors?.(failure.errors);
            notify(missing ?? failure.message, true);
            options.failed?.(failure);
        }

        return null;
    }
}
