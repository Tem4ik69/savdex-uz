import type { PointTab } from '@/market/staff/contract';

/** Экран пункта выдачи: подписи вкладок. Тексты разделов — в text/pt-*.ts рядом с ними. */
const ru = {
    tabs: {
        issue: 'Выдать',
        batches: 'Партии',
        unclaimed: 'Невостребованные',
        cash: 'Наличные',
    } as Record<PointTab, string>,
    /** Код входа из Telegram (components/market/staff/PointCode.tsx) */
    entry: {
        title: 'Код из Telegram',
        text: 'Экран пункта открывается кодом: бот SavdEx пришлёт его в Telegram, привязанный к вашему аккаунту.',
        send: 'Прислать код',
        again: 'Прислать новый код',
        label: 'Код — 6 цифр',
        enter: 'Открыть экран',
        settings: 'Подключить Telegram в настройках',
    },
};

const uz: typeof ru = {
    tabs: {
        issue: 'Berish',
        batches: 'Partiyalar',
        unclaimed: 'Olib ketilmaganlar',
        cash: 'Naqd pul',
    },
    entry: {
        title: 'Telegramdagi kod',
        text: 'Punkt ekrani kod bilan ochiladi: SavdEx boti uni hisobingizga ulangan Telegramga yuboradi.',
        send: 'Kodni yuborish',
        again: 'Yangi kod yuborish',
        label: 'Kod — 6 ta raqam',
        enter: 'Ekranni ochish',
        settings: 'Sozlamalarda Telegramni ulash',
    },
};

export const pointText = { ru, uz };
