-- Роли сайта — менять у заказа в отгрузке только «принят» и «проблема»
-- (столбцы из 2026_12_07_100000_add_market_warehouse_flows, право тогда
-- не выдали: приёмка отгрузки на пункте падала с «нет прав»). Отгрузка,
-- заказ и направление строки по-прежнему не меняются — удалить и завести
-- заново
do $$ begin
    if exists (select from pg_roles where rolname = 'savdex_django') then
        grant update (accepted_at, problem) on market_shipment_orders to savdex_django;
    end if;
end $$;
