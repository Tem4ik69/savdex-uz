import { Printer, Truck } from 'lucide-react';
import { useEffect, useState } from 'react';
import { ScreenLoad } from '@/components/market/staff/Picking';
import { cn } from '@/lib/cn';
import { SampleNote } from '@/layouts/StaffLayout';
import { lang } from '@/market/lang';
import { when } from '@/market/orders';
import type { BatchWarehouse, ReadyPoint, Shipment, StaffAnswer, StaffStatus } from '@/market/staff/contract';
import { staffAction, useStaffData } from '@/market/staff/data';
import { hoursAgo } from '@/market/staff/samples';
import { staffText } from '@/market/text/staff';
import { shipmentsText } from '@/market/text/wh-shipments';

type ShipmentCode = Shipment['status']['code'];

const TONE: Record<ShipmentCode, string> = { draft: 'mk-pill--off', sent: 'mk-pill--warn', delivered: 'mk-pill--ok' };

const status = (code: ShipmentCode): StaffStatus<ShipmentCode> => ({ code, text: lang(shipmentsText).status[code] });

const WAREHOUSE: BatchWarehouse = { code: 'bts-tashkent', name: 'Склад BTS, Ташкент' };

const POINTS: Record<string, { code: string; name: string; address: string }> = {
    'demo-chilanzar': { code: 'demo-chilanzar', name: 'BTS Чиланзар', address: 'Чиланзарский район, ул. Бунёдкор, 12' },
    'demo-yunusabad': { code: 'demo-yunusabad', name: 'BTS Юнусабад', address: 'Юнусабадский район, ул. Амира Темура, 107' },
};

/** Образец GET warehouse/shipments/ready. */
const sampleReady = (): { points: ReadyPoint[] } => ({
    points: [
        { code: 'demo-chilanzar', name: 'BTS Чиланзар', orders: 2 },
        { code: 'demo-yunusabad', name: 'BTS Юнусабад', orders: 3 },
    ],
});

/** Образец GET warehouse/shipments. */
const sampleShipments = (): { shipments: Shipment[] } => ({
    shipments: [
        {
            number: 'P8KD3RX5TA',
            status: status('sent'),
            warehouse: WAREHOUSE,
            pickupPoint: POINTS['demo-yunusabad'],
            orders: [
                { number: 'H7QM2WC9LB', places: null, problem: null },
                { number: 'N3XT8FJ4RD', places: null, problem: null },
            ],
            sentAt: hoursAgo(4),
            deliveredAt: null,
        },
        {
            number: 'P4VN7HE2QC',
            status: status('delivered'),
            warehouse: WAREHOUSE,
            pickupPoint: POINTS['demo-chilanzar'],
            orders: [
                { number: 'D5RK9TB3XE', places: null, problem: null },
                { number: 'G2LW6QN8MF', places: null, problem: 'проблема при приёмке' },
                { number: 'Y9CJ4PZ7KG', places: null, problem: null },
            ],
            sentAt: hoursAgo(28),
            deliveredAt: hoursAgo(25),
        },
    ],
});

/** Мест всего; null — у какого-то заказа мест нет (в схеме их пока нет вовсе). */
const placesOf = (shipment: Shipment): number | null =>
    shipment.orders.reduce<number | null>((total, order) => (total === null || order.places === null ? null : total + order.places), 0);

/**
 * Склад, «Отгрузки»: по пунктам — сколько собранных заказов ждёт, «Сформировать
 * партию» (все собранные заказы пункта), список партий, «Отправить» черновик
 * и лист партии на печать (решение 23.11: обычный принтер) — номер, пункт,
 * заказы и места крупно.
 */
export function Shipments() {
    const L = lang(shipmentsText);
    const S = lang(staffText);
    const ready = useStaffData<{ points: ReadyPoint[] }>('warehouse/shipments/ready', sampleReady);
    const list = useStaffData<{ shipments: Shipment[] }>('warehouse/shipments', sampleShipments);
    const [busy, setBusy] = useState<string | null>(null);
    // Лист на печать: номер партии и счётчик — повторная печать того же листа
    const [print, setPrint] = useState<{ number: string; n: number } | null>(null);
    const points = (ready.data?.points ?? []).filter((p) => p.orders > 0);
    const shipments = list.data?.shipments ?? [];
    const sheet = print ? shipments.find((s) => s.number === print.number) ?? null : null;

    useEffect(() => {
        // Печатаем после отрисовки листа: он скрыт на экране и виден только на бумаге
        if (print) window.print();
    }, [print]);

    async function create(point: ReadyPoint) {
        setBusy(point.code);

        const result = await staffAction<StaffAnswer<'shipment', Shipment>>('warehouse/shipments/create', { pickupPoint: point.code }, ready.sample, S.sampleDone);

        setBusy(null);

        if (result === null) return;

        ready.patch((d) => ({ points: d.points.filter((p) => p.code !== point.code) }));
        list.patch((d) => {
            // Номера образца — условные: настоящие даст сервер
            const seed = Date.now() % 10000;
            const shipment: Shipment = {
                number: `P${String(seed).padStart(4, '0')}SAMPLE`,
                status: status('draft'),
                warehouse: WAREHOUSE,
                pickupPoint: POINTS[point.code] ?? { code: point.code, name: point.name, address: '' },
                orders: Array.from({ length: point.orders }, (_, i) => ({ number: `S${String(30000 + ((seed * 7 + i) % 9999)).padStart(5, '0')}DEMO`, places: null, problem: null })),
                sentAt: null,
                deliveredAt: null,
            };

            return { shipments: [shipment, ...d.shipments] };
        });
    }

    async function send(shipment: Shipment) {
        if (!window.confirm(L.confirmSend(shipment.number, shipment.pickupPoint.name))) return;

        setBusy(shipment.number);

        const result = await staffAction<StaffAnswer<'shipment', Shipment>>(`warehouse/shipments/${shipment.number}/send`, {}, list.sample, S.sampleDone);

        setBusy(null);

        if (result === null) return;

        list.patch((d) => ({ shipments: d.shipments.map((s) => (s.number === shipment.number ? { ...s, status: status('sent'), sentAt: new Date().toISOString() } : s)) }));
    }

    return (
        <>
            <SampleNote show={ready.sample || list.sample} />
            <div className="mk-bar">
                <h2>{L.title}</h2>
            </div>

            <section className="mk-wh2-section">
                <h3>{L.readyTitle}</h3>
                <ScreenLoad data={ready} />
                {ready.data && points.length === 0 && <p className="mk-muted">{L.readyEmpty}</p>}
                {points.length > 0 && (
                    <div className="mk-wh2-list">
                        {points.map((point) => (
                            <article key={point.code} className="mk-wh2-card mk-wh2-ready">
                                <div>
                                    <h3>{point.name}</h3>
                                    <span className="mk-wh2-big">{L.readyOrders(point.orders)}</span>
                                </div>
                                <button type="button" className="mk-btn mk-btn--big" disabled={busy !== null} onClick={() => void create(point)}>
                                    <Truck size={20} aria-hidden /> {L.create}
                                </button>
                            </article>
                        ))}
                    </div>
                )}
            </section>

            <section className="mk-wh2-section">
                <h3>{L.listTitle}</h3>
                <ScreenLoad data={list} />
                {list.data && shipments.length === 0 && <p className="mk-muted">{L.listEmpty}</p>}
                <div className="mk-wh2-list">
                    {shipments.map((shipment) => (
                        <article key={shipment.number} className={cn('mk-wh2-card', shipment.status.code === 'delivered' && 'is-done')}>
                            <div className="mk-wh2-card__hd">
                                <div>
                                    <h3>{shipment.number}</h3>
                                    {shipment.deliveredAt ? (
                                        <span className="mk-muted">{L.deliveredAt(when(shipment.deliveredAt))}</span>
                                    ) : (
                                        shipment.sentAt && <span className="mk-muted">{L.sentAt(when(shipment.sentAt))}</span>
                                    )}
                                </div>
                                <span className={cn('mk-pill', TONE[shipment.status.code])}>{shipment.status.text}</span>
                            </div>
                            <p className="mk-wh2-point">
                                {shipment.pickupPoint.name}
                                {shipment.pickupPoint.address && <small className="mk-muted">{shipment.pickupPoint.address}</small>}
                            </p>
                            <p className="mk-wh2-big">{L.ordersPlaces(shipment.orders.length, placesOf(shipment))}</p>
                            <details className="mk-wh2-details">
                                <summary>{L.showOrders}</summary>
                                <ul>
                                    {shipment.orders.map((order) => (
                                        <li key={order.number}>
                                            <b>{order.number}</b> <span>{S.places(order.places)}</span>
                                            {order.problem && <small className="mk-low"> · {order.problem}</small>}
                                        </li>
                                    ))}
                                </ul>
                            </details>
                            <div className="mk-wh2-actions">
                                {shipment.status.code === 'draft' && (
                                    <button type="button" className="mk-btn mk-btn--big" disabled={busy !== null} onClick={() => void send(shipment)}>
                                        <Truck size={20} aria-hidden /> {L.send}
                                    </button>
                                )}
                                <button type="button" className="mk-btn mk-btn--ghost mk-btn--big" onClick={() => setPrint({ number: shipment.number, n: (print?.n ?? 0) + 1 })}>
                                    <Printer size={20} aria-hidden /> {L.print}
                                </button>
                            </div>
                        </article>
                    ))}
                </div>
            </section>
            <p className="mk-hint">{L.hint}</p>

            {sheet && <PackingList shipment={sheet} />}
        </>
    );
}

/** Лист партии для печати: на экране скрыт, на бумаге — только он (staff-warehouse-b.css, @media print). */
function PackingList({ shipment }: { shipment: Shipment }) {
    const L = lang(shipmentsText);
    const places = placesOf(shipment);

    return (
        <div className="mk-wh2-print" aria-hidden>
            <h1>{L.sheetTitle(shipment.number)}</h1>
            <p className="mk-wh2-print__to">
                <span>{L.sheetFrom}:</span> <b>{shipment.warehouse.name}</b>
            </p>
            <p className="mk-wh2-print__to">
                <span>{L.sheetTo}:</span> <b>{shipment.pickupPoint.name}</b>
                {shipment.pickupPoint.address && <small>{shipment.pickupPoint.address}</small>}
            </p>
            <p className="mk-wh2-print__total">{L.sheetTotal(shipment.orders.length, places)}</p>
            <table>
                <thead>
                    <tr>
                        <th>{L.sheetOrder}</th>
                        <th>{L.sheetPlaces}</th>
                        <th>{L.sheetCheck}</th>
                    </tr>
                </thead>
                <tbody>
                    {shipment.orders.map((order) => (
                        <tr key={order.number}>
                            <td>{order.number}</td>
                            <td>{order.places ?? '—'}</td>
                            <td />
                        </tr>
                    ))}
                </tbody>
            </table>
            <div className="mk-wh2-print__sign">
                <span>{L.sheetGave}: ____________________</span>
                <span>{L.sheetTook}: ____________________</span>
            </div>
            <small>{L.sheetPrinted(when(new Date().toISOString()))}</small>
        </div>
    );
}
