/**
 * Контракт экранов склада и пункта выдачи — по ответам сервера
 * (python/savdex/market/staff_api.py, проверки —
 * python/tests/test_market_staff_api.py). Описание адресов —
 * docs/marketplace.md, раздел «Экраны склада и пункта — контракт».
 *
 * Все адреса — /market/api/warehouse/… и /market/api/point/…: только
 * сотруднику своего склада или пункта (иначе 403 {message}), запись — POST
 * с токеном, ошибки — 422 {message, errors} или 409 {message}; номер, которого
 * нет или он чужой, — 404 {message}. Списки — в обёртке ({supplies},
 * {stock}, …), действия отвечают {message, <изменённый объект>}. Даты —
 * ISO в UTC («2026-12-06T09:15:00Z»), суммы — сумы (целые, с тийинами —
 * дробные). Тексты статусов сервер пока отдаёт по-русски.
 *
 * Чего на сервере ещё нет (нужна схема): «собран» (picking/<номер>/done),
 * списания (writeoffs), вывоз (removals, me/removals), брак при возврате.
 * Эти адреса отвечают 404 — экран показывает образец того же вида
 * (staff/samples.ts) с пометкой «Образец», где образец разрешён.
 */

/** Статус с сервера: код для логики и текст для показа. */
export interface StaffStatus<C extends string = string> {
    code: C;
    text: string;
}

/** Ответ действия: {message, <изменённый объект>} — например, {message, supply}. */
export type StaffAnswer<K extends string, T> = { message: string } & { [key in K]: T };

/** Строка товара: вариант и подпись (у вывоза и списаний — по предложению, адресов ещё нет). */
export interface StockLine {
    variantId: number;
    title: string;
    /** «Синий, XL» — значения вариантов через запятую; у товара без вариантов — пусто */
    options: string;
    sku: string | null;
    /** Ячейка склада: в схеме их пока нет — сервер отдаёт null */
    cell?: string | null;
    quantity: number;
}

/** Строка товара так, как её отдаёт сервер: ячейка есть всегда (пока — null). */
export interface ItemLine extends StockLine {
    cell: string | null;
}

/** Склад-отправитель партии. */
export interface BatchWarehouse {
    code: string;
    name: string;
}

/** Пункт выдачи партии. */
export interface BatchPoint {
    code: string;
    name: string;
    address: string;
}

// ── Склад ────────────────────────────────────────────────────────────

/**
 * GET warehouse/me — свой склад и сотрудник. counts: supplies — поставки
 * ждут приёмки; picking — заказы к сборке; shipments — партии-черновики;
 * returns — возвратные партии в пути.
 */
export interface WarehouseMe {
    warehouse: { code: string; name: string; address: string };
    staff: { name: string };
    counts: Record<'supplies' | 'picking' | 'shipments' | 'returns', number>;
}

export type WarehouseTab = 'supplies' | 'receiving' | 'stock' | 'picking' | 'shipments' | 'returns' | 'removals' | 'writeoffs';

/** GET warehouse/supplies?status=submitted|received|rejected → {supplies} — поставки продавцов на этот склад. */
export interface WarehouseSupply {
    number: string;
    status: StaffStatus<'submitted' | 'received' | 'rejected'>;
    seller: { name: string };
    /** День, без часов: «2026-12-07» */
    expectedAt: string | null;
    note: string | null;
    /** Причина отказа склада — у отказанных */
    rejectReason: string | null;
    items: { itemId: number; variantId: number; title: string; options: string; declared: number; accepted: number | null; defect: number | null }[];
    submittedAt: string | null;
    receivedAt: string | null;
}
// POST warehouse/supplies/<номер>/receive {items: [{itemId, accepted, defect}]} → {message, supply}; не по каждой строке — 409
// POST warehouse/supplies/<номер>/reject {reason} (не короче 10 знаков, иначе 422) → {message, supply}

/** GET warehouse/stock?q= → {stock} — остатки склада. */
export interface WarehouseStockRow extends ItemLine {
    seller: { name: string };
    /** quantity — на полке всего; reserved — под заказы; defect — брак (пока не учитывается: всегда 0) */
    reserved: number;
    defect: number;
}

/** GET warehouse/picking → {orders} — заказы к сборке (оплачены картой или «при получении», собираются). */
export interface PickingOrder {
    number: string;
    /** assembled («собран») — когда появится picking/<номер>/done; пока сервер его не отдаёт */
    status: StaffStatus<'paid' | 'assembling' | 'assembled'>;
    pickupPoint: { code: string; name: string };
    items: ItemLine[];
    createdAt: string;
}
// POST warehouse/picking/<номер>/start → {message, order}; уже собирается — 409
// POST warehouse/picking/<номер>/done {places} — ещё нет (404): партию формируют из «собирается»

/** Заказ в партии склад → пункт. */
export interface BatchOrder {
    number: string;
    /** Мест в схеме нет — пока null (экран пишет «—») */
    places: number | null;
    /** Пункт отметил проблему при приёмке (заказ остался «в пути») */
    problem: string | null;
}

/** GET warehouse/shipments → {shipments} — партии склад → пункт (кроме отменённых). */
export interface Shipment {
    number: string;
    status: StaffStatus<'draft' | 'sent' | 'delivered'>;
    warehouse: BatchWarehouse;
    pickupPoint: BatchPoint;
    orders: BatchOrder[];
    sentAt: string | null;
    deliveredAt: string | null;
}
// GET warehouse/shipments/ready → {points: [{code, name, orders}]} — сколько заказов «собирается» ждёт отгрузки по пунктам
// POST warehouse/shipments/create {pickupPoint} → 201 {message, shipment}
// POST warehouse/shipments/<номер>/send → {message, shipment}

/** Строка GET warehouse/shipments/ready. */
export interface ReadyPoint {
    code: string;
    name: string;
    orders: number;
}

/** GET warehouse/returns → {returns} — возвратные партии из пунктов (невостребованные и отказы). */
export interface ReturnBatch {
    number: string;
    status: StaffStatus<'sent' | 'received'>;
    warehouse: BatchWarehouse;
    pickupPoint: BatchPoint;
    /** reason — причина отмены заказа текстом, как записана (может быть пустой) */
    orders: { number: string; reason: string; items: ItemLine[] }[];
    sentAt: string | null;
    receivedAt: string | null;
}
// POST warehouse/returns/<номер>/receive {items?: [{order, variantId, good, defect}]} → {message, batch};
// пока принимает возврат целиком годным: defect > 0 — 422 с текстом

/** GET warehouse/removals — заявки продавцов на вывоз (адреса ещё нет — образец). */
export interface Removal {
    number: string;
    status: StaffStatus<'requested' | 'ready' | 'done' | 'cancelled'>;
    seller: { name: string };
    /** kind: годный остаток или брак */
    items: (StockLine & { kind: 'good' | 'defect' })[];
    requestedAt: string;
    doneAt: string | null;
}
// POST warehouse/removals/<номер>/ready → «собран, ждёт продавца»; POST …/done → «вывезен» (движение return_to_seller)

/** GET warehouse/writeoffs — заявки на списание; подтверждает администратор (решение 23.11, №7). Адреса ещё нет — образец. */
export interface Writeoff {
    number: string;
    status: StaffStatus<'requested' | 'approved' | 'rejected'>;
    line: StockLine;
    reason: string;
    author: { name: string };
    createdAt: string;
}
// POST warehouse/writeoffs/create {variantId, quantity, reason} → заявка

// ── Пункт выдачи ─────────────────────────────────────────────────────

/** GET point/me — свой пункт и сотрудник. counts: batches — партии в пути; issue — ждут выдачи; unclaimed — к возврату. */
export interface PointMe {
    point: { code: string; name: string; address: string; hours: string | null };
    staff: { name: string };
    counts: Record<'batches' | 'issue' | 'unclaimed', number>;
}

/**
 * Вход на экран пункта — после пароля ещё код из Telegram: пока его нет,
 * адреса point/… отвечают 401 {message, needCode: true}.
 * POST point/code/send → {message, ttl}; 409 {message, settings} — Telegram
 * не привязан; 429 — рано. POST point/code/verify {code} → {message}; 422 — errors.code.
 */
export interface PointCodeSent {
    message: string;
    ttl: number;
}

export type PointTab = 'batches' | 'issue' | 'unclaimed' | 'cash';

/** GET point/batches → {batches} — партии со склада в этот пункт: в пути и принятые. */
export interface PointBatch extends Omit<Shipment, 'status'> {
    status: StaffStatus<'sent' | 'delivered'>;
}
// POST point/batches/<номер>/accept {problems?: [{order, note}]} → {message, batch}: заказы «можно забрать», кроме проблемных

/**
 * GET point/orders/<номер> → {order} — заказ по номеру с наклейки, перед
 * вводом кода. Имени и телефона покупателя нет (решение 23.11); сумма —
 * только «при получении». Нет или чужой — 404 {message}.
 */
export interface PointOrder {
    number: string;
    /** code — код заказа: ready («можно забрать»), in_transit, issued, cancelled… */
    status: StaffStatus;
    /** Мест в схеме нет — пока null */
    places: number | null;
    /** К оплате при получении; null — оплачен картой или уже не к выдаче */
    toPay: number | null;
    /** Ждёт покупателя до — только пока «можно забрать» */
    until: string | null;
    /** Ввод кода закрыт до — после 5 неверных кодов */
    lockedUntil: string | null;
    attemptsLeft: number;
    /** Можно вводить код: «можно забрать» и без паузы */
    canIssue: boolean;
    /** Можно оформить отказ: «можно забрать» */
    canRefuse: boolean;
}

/**
 * POST point/orders/<номер>/issue {code} → 200 IssueAnswer (и неудача — 200).
 * Заказ уже не ждёт выдачи — 409 {message}; нет или чужой — 404 {message}.
 */
export interface IssueAnswer {
    /** staff_limit — у сотрудника больше 20 неверных кодов за час: ввод закрыт ему, а не заказу */
    result: 'issued' | 'wrong' | 'locked' | 'staff_limit';
    attemptsLeft: number;
    lockedUntil: string | null;
    message: string;
    order: PointOrder;
}
// POST point/orders/<номер>/refuse {reason} (обязательна, иначе 422) → {message, order} — отказ целиком (решение 23.11, №4)

/** GET point/unclaimed → {orders} — не забрали в срок и отказы, ещё в пункте. */
export interface UnclaimedOrder {
    number: string;
    /** Мест в схеме нет — пока null */
    places: number | null;
    reason: StaffStatus<'expired' | 'refused'>;
    readyAt: string | null;
    /** Номер возвратной партии, если уже собрана */
    returnBatch: string | null;
}
// POST point/returns/create {orders: [номер]} → 201 {message, batch: ReturnBatch} — партия сразу «уехала»

/** GET point/cash?date=ГГГГ-ММ-ДД — наличные за день (по Ташкенту) по пункту. */
export interface PointCash {
    date: string;
    /** staff — кто выдал; нет — «—» */
    orders: { number: string; amount: number; issuedAt: string; staff: string }[];
    total: number;
}

// ── Продавец: «Вывоз» ────────────────────────────────────────────────

/**
 * GET me/removals — свои заявки на вывоз со склада (годный остаток или
 * брак — брак ждёт вывоза продавцом, решение 23.11, №3). Адресов ещё нет
 * (нужна схема) — образец.
 */
export interface SellerRemoval {
    number: string;
    status: StaffStatus<'requested' | 'ready' | 'done' | 'cancelled'>;
    warehouse: { name: string; address: string };
    items: (StockLine & { kind: 'good' | 'defect' })[];
    requestedAt: string;
    doneAt: string | null;
    canCancel: boolean;
}
/** GET me/removals/available — что можно вывезти: по вариантам годное и брак на складах. */
export interface RemovalAvailable {
    warehouse: { code: string; name: string; address: string };
    items: (StockLine & { good: number; defect: number })[];
}
// POST me/removals/create {warehouse, items: [{variantId, kind, quantity}]} → {message, removal}
// POST me/removals/<номер>/cancel — пока склад не собрал
