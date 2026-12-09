-- Маркетплейс, склад: списание и вывоз продавцу — только по заявке.
--
-- Миграция 2026_12_07_100000 оставила путь «по одной причине», пока код
-- не перейдёт на заявки. Код перешёл (PR #42, Шерзод): списание пишет
-- только подтверждённая заявка (writeoff_id), вывоз — строка заявки
-- (removal_item_id); руками — только инвентаризация и перевод в брак.
-- Теперь это держит и база: движение «списание» без заявки и «вывоз
-- продавцу» без строки заявки не запишутся ни кодом, ни руками в базе.
--
-- Старых движений «по причине» нет (тестовый сервер, 07.12 — 0 строк;
-- на боевом таблиц склада ещё нет): проверка — сразу по всей таблице.
-- Если такие строки всё же найдутся, миграция остановится с ошибкой
-- проверки и ничего не изменит.

alter table market_stock_movements drop constraint market_stock_movements_ref_check;

-- Основание: приёмка — строка поставки; выдача и возврат — заказ;
-- списание — подтверждённая заявка; вывоз — строка заявки на вывоз;
-- инвентаризация — причина; в брак — заказ или причина. Заявки — только
-- у своего вида движения
alter table market_stock_movements add constraint market_stock_movements_ref_check check (
    (kind <> 'receipt' or supply_item_id is not null)
    and (kind not in ('issue', 'customer_return') or order_id is not null)
    and (kind <> 'writeoff' or writeoff_id is not null)
    and (kind <> 'return_to_seller' or removal_item_id is not null)
    and (kind <> 'adjust' or reason is not null)
    and (kind <> 'to_defect' or order_id is not null or reason is not null)
    and (writeoff_id is null or kind = 'writeoff')
    and (removal_item_id is null or kind = 'return_to_seller')
);
