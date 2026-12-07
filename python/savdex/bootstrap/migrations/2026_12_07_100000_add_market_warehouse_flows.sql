-- Маркетплейс, склад — что просили Шерзод и Жавохир для кода и экранов (ТЗ
-- «2026-11-23 Команда — склад маркетплейса SavdEx»; решение Нозима 07.12:
-- денежные статусы заказа не трогаем, путь товара — отдельными полями).
--
--   1. Статус «собран» (assembled) между «в сборке» и «в пути»; у заказа —
--      кто и когда собрал и число мест.
--   2. Отказ при получении и «не востребован» — не новые статусы:
--      деньги идут прежним путём (отменён / ждёт возврата денег), а путь
--      товара — pickup_outcome и returned_at (вернулся на склад).
--   3. Брак — отдельный остаток (market_warehouse_defects): у движения —
--      сорт (grade: good / defect); брак к продаже не идёт.
--   4. Списание двумя людьми — заявка (market_writeoffs): подтверждает не
--      автор; движение «списание» — по подтверждённой заявке, ровно на её
--      количество, один раз.
--   5. Вывоз продавцу — заявка (market_removals, market_removal_items);
--      движение «вывоз продавцу» — по строке заявки, ровно на её количество.
--   6. Строку поставки можно удалить, пока поставку не приняли.
--   7. Заказ в отгрузке: когда принят на месте и текст проблемы.
--
-- Только добавляет. Существующий код работает как работал: списание и
-- вывоз по одной причине (без заявки) пока разрешены — обязательной заявку
-- сделает отдельная миграция, когда код перейдёт на заявки (как строгая
-- проверка остатков, ТЗ маркетплейса 11.3).

-- ── 1. «Собран» и число мест ───────────────────────────────────────
alter table market_orders drop constraint market_orders_status_check;
alter table market_orders add constraint market_orders_status_check check (status in (
    'created', 'paid', 'cash_on_pickup', 'assembling', 'assembled', 'in_transit', 'ready', 'issued',
    'cancelled', 'refund_pending', 'refunded'
));
alter table market_order_parts drop constraint market_order_parts_status_check;
alter table market_order_parts add constraint market_order_parts_status_check check (status in (
    'created', 'paid', 'cash_on_pickup', 'assembling', 'assembled', 'in_transit', 'ready', 'issued',
    'cancelled', 'refund_pending', 'refunded'
));

-- places — мест (коробок) у собранного заказа: на листе отгрузки и у пункта.
-- «Собран» — только с местами и временем сборки
alter table market_orders
    add column assembled_at timestamp(0) without time zone,
    add column assembled_by bigint references users (id) on delete restrict,
    add column places smallint,
    add constraint market_orders_places_check check (places is null or places between 1 and 99),
    add constraint market_orders_assembled_check check (
        status <> 'assembled' or (places is not null and assembled_at is not null)
    );

-- ── 2. Путь товара после пункта ────────────────────────────────────
-- pickup_outcome: refused — отказ при получении, unclaimed — не забрали в
-- срок; только у закрытого заказа (отменён, ждёт возврата денег, деньги
-- возвращены). returned_at — товар принят обратно на склад.
alter table market_orders
    add column pickup_outcome varchar(16),
    add column pickup_outcome_at timestamp(0) without time zone,
    add column returned_at timestamp(0) without time zone,
    add constraint market_orders_pickup_outcome_check check (
        (pickup_outcome is null or pickup_outcome in ('refused', 'unclaimed'))
        and ((pickup_outcome is null) = (pickup_outcome_at is null))
        and (pickup_outcome is null or status in ('cancelled', 'refund_pending', 'refunded'))
        and (returned_at is null or pickup_outcome is not null)
    );

-- ── 7. Заказ в отгрузке: принят на месте, проблема ─────────────────
alter table market_shipment_orders
    add column accepted_at timestamp(0) without time zone,
    add column problem varchar(500);

-- ── 6. Строка поставки — удалить до приёмки ────────────────────────
create or replace function market_supply_items_guard() returns trigger
language plpgsql as $$
begin
    if old.quantity_accepted is not null or not exists (
        select from market_supplies where id = old.supply_id and status in ('draft', 'submitted')
    ) then
        raise exception 'market_supply_items %: поставка уже принята или закрыта — строку не удалить',
            old.id
            using errcode = 'insufficient_privilege';
    end if;

    return old;
end $$;

create trigger market_supply_items_delete_guard
    before delete on market_supply_items
    for each row execute function market_supply_items_guard();

-- ── 3. Брак — отдельный остаток ────────────────────────────────────
-- Пишет только триггер движений (market_stock_apply); у сайта — чтение.
create table market_warehouse_defects (
    warehouse_id bigint not null references market_warehouses (id) on delete restrict,
    variant_id bigint not null,
    product_id bigint not null,
    quantity integer not null default 0,
    updated_at timestamp(0) without time zone not null default (now() at time zone 'utc'),
    primary key (warehouse_id, variant_id),
    constraint market_warehouse_defects_variant_fkey foreign key (variant_id, product_id)
        references market_product_variants (id, product_id) on delete restrict,
    constraint market_warehouse_defects_quantity_check check (quantity >= 0)
);

create index market_warehouse_defects_variant_index on market_warehouse_defects (variant_id);

-- ── 4. Заявка на списание ──────────────────────────────────────────
-- Подаёт склад (requested_by), решает администратор (decided_by) — не
-- автор. status: requested — ждёт решения, approved — подтверждена,
-- rejected — отказ (с причиной), cancelled — автор отозвал.
create table market_writeoffs (
    id bigserial primary key,
    number varchar(16) not null,
    warehouse_id bigint not null references market_warehouses (id) on delete restrict,
    variant_id bigint not null,
    product_id bigint not null,
    grade varchar(8) not null default 'good',
    quantity integer not null,
    reason varchar(1000) not null,
    status varchar(16) not null default 'requested',
    requested_by bigint not null references users (id) on delete restrict,
    decided_by bigint references users (id) on delete restrict,
    decided_at timestamp(0) without time zone,
    reject_reason varchar(1000),
    created_at timestamp(0) without time zone not null default (now() at time zone 'utc'),
    updated_at timestamp(0) without time zone not null default (now() at time zone 'utc'),
    constraint market_writeoffs_number_unique unique (number),
    constraint market_writeoffs_number_check check (number ~ '^[0-9A-Z]{8,16}$'),
    constraint market_writeoffs_variant_fkey foreign key (variant_id, product_id)
        references market_product_variants (id, product_id) on delete restrict,
    constraint market_writeoffs_line_unique unique (id, warehouse_id, variant_id, grade),
    constraint market_writeoffs_grade_check check (grade in ('good', 'defect')),
    constraint market_writeoffs_quantity_check check (quantity between 1 and 100000),
    constraint market_writeoffs_reason_check check (length(btrim(reason)) >= 3),
    constraint market_writeoffs_status_check
        check (status in ('requested', 'approved', 'rejected', 'cancelled')),
    -- Списание — двумя людьми: решает не автор
    constraint market_writeoffs_two_people_check
        check (decided_by is null or decided_by <> requested_by),
    constraint market_writeoffs_decision_check check (
        ((status in ('approved', 'rejected')) = (decided_by is not null))
        and ((decided_by is null) = (decided_at is null))
        and ((status = 'rejected') = (reject_reason is not null))
    )
);

create index market_writeoffs_warehouse_index on market_writeoffs (warehouse_id, status, created_at);

-- Решённая заявка не меняется; что списать — после подачи тоже
create or replace function market_writeoffs_guard() returns trigger
language plpgsql as $$
begin
    if new.warehouse_id <> old.warehouse_id or new.variant_id <> old.variant_id
        or new.grade <> old.grade or new.quantity <> old.quantity
        or new.requested_by <> old.requested_by
    then
        raise exception 'market_writeoffs %: что, сколько и кто подал — не меняются', old.id
            using errcode = 'insufficient_privilege';
    end if;

    if old.status <> 'requested' then
        raise exception 'market_writeoffs %: заявка уже решена (%)', old.id, old.status
            using errcode = 'insufficient_privilege';
    end if;

    return new;
end $$;

create trigger market_writeoffs_update_guard
    before update on market_writeoffs
    for each row execute function market_writeoffs_guard();

-- ── 5. Заявка на вывоз продавцу ────────────────────────────────────
-- Продавец подаёт (requested), склад собирает (ready) и отдаёт (done);
-- продавец может отозвать, пока не собрали (cancelled).
create table market_removals (
    id bigserial primary key,
    number varchar(16) not null,
    seller_id bigint not null references market_sellers (id) on delete restrict,
    warehouse_id bigint not null references market_warehouses (id) on delete restrict,
    status varchar(16) not null default 'requested',
    note varchar(1000),
    requested_by bigint references users (id) on delete set null,
    ready_at timestamp(0) without time zone,
    ready_by bigint references users (id) on delete restrict,
    done_at timestamp(0) without time zone,
    done_by bigint references users (id) on delete restrict,
    cancelled_at timestamp(0) without time zone,
    created_at timestamp(0) without time zone not null default (now() at time zone 'utc'),
    updated_at timestamp(0) without time zone not null default (now() at time zone 'utc'),
    constraint market_removals_number_unique unique (number),
    constraint market_removals_number_check check (number ~ '^[0-9A-Z]{8,16}$'),
    constraint market_removals_id_seller_unique unique (id, seller_id),
    constraint market_removals_status_check
        check (status in ('requested', 'ready', 'done', 'cancelled')),
    constraint market_removals_status_times_check check (
        ((status in ('ready', 'done')) = (ready_at is not null))
        and ((ready_at is null) = (ready_by is null))
        and ((status = 'done') = (done_at is not null))
        and ((done_at is null) = (done_by is null))
        and ((status = 'cancelled') = (cancelled_at is not null))
    )
);

create index market_removals_seller_index on market_removals (seller_id, created_at desc);
create index market_removals_warehouse_index on market_removals (warehouse_id, status, created_at);

-- Строка вывоза: товар — только этого продавца, вариант — этого товара
create table market_removal_items (
    id bigserial primary key,
    removal_id bigint not null,
    seller_id bigint not null,
    product_id bigint not null,
    variant_id bigint not null,
    grade varchar(8) not null default 'good',
    quantity integer not null,
    created_at timestamp(0) without time zone not null default (now() at time zone 'utc'),
    constraint market_removal_items_removal_fkey foreign key (removal_id, seller_id)
        references market_removals (id, seller_id) on delete cascade,
    constraint market_removal_items_product_fkey foreign key (product_id, seller_id)
        references market_products (id, seller_id) on delete restrict,
    constraint market_removal_items_variant_fkey foreign key (variant_id, product_id)
        references market_product_variants (id, product_id) on delete restrict,
    constraint market_removal_items_unique unique (removal_id, variant_id, grade),
    constraint market_removal_items_line_unique unique (id, variant_id, grade),
    constraint market_removal_items_grade_check check (grade in ('good', 'defect')),
    constraint market_removal_items_quantity_check check (quantity between 1 and 100000)
);

create index market_removal_items_variant_index on market_removal_items (variant_id);

-- ── Движения: сорт, заявки ─────────────────────────────────────────
-- grade: good — годное (остаток склада и варианта), defect — брак
-- (market_warehouse_defects). Новый вид to_defect — перевод годного в брак
-- (например, возврат из пункта оказался браком): годное −, брак +.
alter table market_stock_movements
    add column grade varchar(8) not null default 'good',
    add column writeoff_id bigint,
    add column removal_item_id bigint;

alter table market_stock_movements
    drop constraint market_stock_movements_kind_check,
    drop constraint market_stock_movements_sign_check,
    drop constraint market_stock_movements_ref_check;

alter table market_stock_movements
    add constraint market_stock_movements_kind_check check (kind in (
        'receipt', 'customer_return', 'issue', 'writeoff', 'return_to_seller', 'adjust', 'to_defect'
    )),
    add constraint market_stock_movements_grade_check check (
        grade in ('good', 'defect')
        and (kind not in ('issue', 'customer_return') or grade = 'good')
        and (kind <> 'to_defect' or grade = 'defect')
    ),
    add constraint market_stock_movements_sign_check check (
        quantity <> 0
        and (kind not in ('receipt', 'customer_return', 'to_defect') or quantity > 0)
        and (kind not in ('issue', 'writeoff', 'return_to_seller') or quantity < 0)
    ),
    -- Основание: приёмка — строка поставки; выдача и возврат — заказ;
    -- списание — заявка или (пока) причина; вывоз — строка заявки или
    -- (пока) причина; инвентаризация — причина; в брак — заказ или причина.
    -- Заявки — только у своего вида движения
    add constraint market_stock_movements_ref_check check (
        (kind <> 'receipt' or supply_item_id is not null)
        and (kind not in ('issue', 'customer_return') or order_id is not null)
        and (kind <> 'writeoff' or writeoff_id is not null or reason is not null)
        and (kind <> 'return_to_seller' or removal_item_id is not null or reason is not null)
        and (kind <> 'adjust' or reason is not null)
        and (kind <> 'to_defect' or order_id is not null or reason is not null)
        and (writeoff_id is null or kind = 'writeoff')
        and (removal_item_id is null or kind = 'return_to_seller')
    ),
    add constraint market_stock_movements_writeoff_fkey
        foreign key (writeoff_id, warehouse_id, variant_id, grade)
        references market_writeoffs (id, warehouse_id, variant_id, grade) on delete restrict,
    add constraint market_stock_movements_removal_item_fkey
        foreign key (removal_item_id, variant_id, grade)
        references market_removal_items (id, variant_id, grade) on delete restrict;

-- Приёмка: годное и брак строки — по движению каждое, один раз
drop index market_stock_movements_receipt_unique;
create unique index market_stock_movements_receipt_unique on market_stock_movements (supply_item_id, grade)
    where kind = 'receipt';
-- Заявка на списание и строка вывоза — одним движением
create unique index market_stock_movements_writeoff_unique on market_stock_movements (writeoff_id)
    where writeoff_id is not null;
create unique index market_stock_movements_removal_item_unique
    on market_stock_movements (removal_item_id) where removal_item_id is not null;

-- Движение → остатки, в той же транзакции, от имени владельца. Годное —
-- остаток склада и варианта; брак — остаток брака; перевод в брак — оба.
-- Минус, остаток ниже резерва — ошибка проверки, движение не пишется.
--
-- Приёмка — ровно принятое (годное) или брак строки принятой поставки, на
-- её склад. Списание по заявке — только подтверждённой, ровно её
-- количество. Вывоз по строке заявки — у собранной или отданной заявки
-- того же склада, ровно количество строки.
create or replace function market_stock_apply() returns trigger
language plpgsql security definer set search_path = public, pg_temp as $$
begin
    if new.kind = 'receipt' and not exists (
        select from market_supply_items i
        join market_supplies s on s.id = i.supply_id
        where i.id = new.supply_item_id
            and s.status = 'received'
            and s.warehouse_id = new.warehouse_id
            and new.quantity = case new.grade when 'good' then i.quantity_accepted
                                              else i.quantity_defect end
    ) then
        raise exception 'market_stock_movements: приёмка не совпадает с поставкой (строка %)',
            new.supply_item_id
            using errcode = 'check_violation';
    end if;

    if new.writeoff_id is not null and not exists (
        select from market_writeoffs w
        where w.id = new.writeoff_id and w.status = 'approved' and w.quantity = -new.quantity
    ) then
        raise exception 'market_stock_movements: списание без подтверждённой заявки или не на её количество (заявка %)',
            new.writeoff_id
            using errcode = 'check_violation';
    end if;

    if new.removal_item_id is not null and not exists (
        select from market_removal_items i
        join market_removals r on r.id = i.removal_id
        where i.id = new.removal_item_id
            and r.status in ('ready', 'done')
            and r.warehouse_id = new.warehouse_id
            and i.quantity = -new.quantity
    ) then
        raise exception 'market_stock_movements: вывоз не совпадает с заявкой (строка %)',
            new.removal_item_id
            using errcode = 'check_violation';
    end if;

    if new.grade = 'defect' then
        insert into market_warehouse_defects (warehouse_id, variant_id, product_id, quantity)
        values (new.warehouse_id, new.variant_id, new.product_id, 0)
        on conflict (warehouse_id, variant_id) do nothing;

        update market_warehouse_defects
            set quantity = quantity + new.quantity, updated_at = (now() at time zone 'utc')
            where warehouse_id = new.warehouse_id and variant_id = new.variant_id;
    end if;

    if new.grade = 'good' or new.kind = 'to_defect' then
        -- Годное: прибавка движения; перевод в брак — убавка
        insert into market_warehouse_stock (warehouse_id, variant_id, product_id, quantity)
        values (new.warehouse_id, new.variant_id, new.product_id, 0)
        on conflict (warehouse_id, variant_id) do nothing;

        update market_warehouse_stock
            set quantity = quantity + case when new.kind = 'to_defect' then -new.quantity
                                           else new.quantity end,
                updated_at = (now() at time zone 'utc')
            where warehouse_id = new.warehouse_id and variant_id = new.variant_id;

        update market_product_variants
            set stock = stock + case when new.kind = 'to_defect' then -new.quantity
                                     else new.quantity end,
                updated_at = (now() at time zone 'utc')
            where id = new.variant_id;
    end if;

    return null;
end $$;

revoke all on function market_stock_apply() from public;

-- ── Права роли Django ──────────────────────────────────────────────
-- Заявки — читать, заводить, менять статус; строку вывоза — и удалить (до
-- сборки решает код); строку поставки — удалить (до приёмки держит
-- триггер). Остаток брака — только читать (пишет триггер).
do $$ begin
    if exists (select from pg_roles where rolname = 'savdex_django') then
        grant select, insert, update on market_writeoffs, market_removals to savdex_django;
        grant select, insert, delete on market_removal_items to savdex_django;
        grant delete on market_supply_items to savdex_django;
        grant select on market_warehouse_defects to savdex_django;
        revoke insert, update, delete, truncate on market_warehouse_defects from savdex_django;
        revoke delete, truncate on market_writeoffs, market_removals from savdex_django;
        grant usage on sequence
            market_writeoffs_id_seq, market_removals_id_seq, market_removal_items_id_seq
        to savdex_django;
    end if;
end $$;
