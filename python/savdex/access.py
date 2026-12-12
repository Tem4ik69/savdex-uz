"""
Права в админке — копия App\\Support\\AdminAccess и User::hasAdminAbility.

Кто какой раздел видит и что в нём может. Нужна Django-разделам
админки (этап 2): право, которого нет в PHP, открыло бы человеку лишнее,
а недостающее — закрыло бы нужное. Поэтому это не пересказ, а копия
буква в букву, и совпадение с PHP проверяет tests/test_access_parity.py:
наборы прав каждой роли, «только свои записи» и выдачи/отзывы поштучно.

Правите матрицу в PHP — правьте и здесь; тест покажет, что забыли.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

SUPERADMIN = "superadmin"
#: Мегаадмин — те же права, что у суперадмина, плюс одно: только он
#: назначает и снимает суперадминов. Самого мегаадмина в панели не
#: назначить и не снять — только на сервере, командой manage.py admin
#: (accounts/hierarchy.py)
MEGAADMIN = "megaadmin"
MODERATOR = "moderator"

#: AdminAccess::ROLES — порядок тоже, он печатается в подсказках
ROLES: dict[str, str] = {
    "megaadmin": "Мегаадмин",
    "superadmin": "Суперадмин",
    "admin": "Администратор",
    "sales": "Отдел продаж",
    "supplier_manager": "Менеджер поставщиков",
    "buyer_manager": "Менеджер покупателей",
    "moderator": "Модератор",
    "finance": "Финансы",
    "support": "Поддержка",
    "content_manager": "Контент-менеджер",
    # Маркетплейс, этап 3 (docs/marketplace-security.md, раздел 4): склад —
    # сборка, отгрузка и выдача заказов без денег; касса — начисления,
    # выплаты продавцам и ручные возвраты, без правки заказов и остатков
    "warehouse": "Склад маркетплейса",
    "cashier": "Касса маркетплейса",
    # Пункт выдачи маркетплейса: принять отгрузку, выдать заказ по коду,
    # отправить невостребованные на склад — только в своём пункте
    # (market_pickup_point_staff)
    "pickup_point": "Пункт выдачи маркетплейса",
    # ИИ-помощник Лиана (Claude у директора Anjir Group): не человек, а
    # служебная учётка шлюза /py/liana/ — см. SERVICE_ROLES
    "liana": "ИИ-помощник Лиана",
}

#: Служебные роли: учётка работает не в панели, а через свой шлюз. В
#: панель, в API склада и на кассу её не пускают ни паролем, ни сессией
#: сайта (bridge.load_admin, adminlogin), а лично выданные права к роли
#: не добавляются — потолок задаёт матрица; отозвать лишнее можно
#: (решение владельца 12.12.2026: «чтобы она не могла ничего левого
#: делать»)
SERVICE_ROLES: frozenset[str] = frozenset({"liana"})

#: Роли, которые предлагает панель: мегаадмина назначают только на сервере
PANEL_ROLES: dict[str, str] = {code: label for code, label in ROLES.items() if code != MEGAADMIN}

#: AdminAccess::ACTIONS
ACTIONS: dict[str, str] = {
    "view": "Смотреть",
    "create": "Создавать",
    "edit": "Изменять",
    "delete": "Удалять",
    "moderate": "Модерировать",
    "export": "Выгружать",
    "import": "Загружать",
}

#: AdminAccess::SECTIONS
SECTIONS: dict[str, str] = {
    "users": "Пользователи",
    "roles": "Роли и права",
    "audit": "Журнал действий",
    "dashboard": "Показатели площадки",
    "companies": "Компании",
    "listings": "Объявления и товары",
    "tenders": "Тендеры и потребности",
    "ittasks": "Заказы на услуги",
    "documents": "Документы на проверку",
    "resumes": "Резюме соискателей",
    "reviews": "Отзывы",
    "complaints": "Жалобы на контакты",
    "leads": "Лиды",
    "deals": "Сделки",
    "contacts": "Контакты",
    "tasks": "Задачи",
    "communications": "Коммуникации",
    "pipelines": "Этапы воронки",
    "prospects": "Потенциальные клиенты",
    # Маркетплейс (savdex/market): продавцы и товары — модерация; категории
    # и характеристики — справочник витрины. Денег здесь нет: касса
    # маркетплейса — отдельным разделом, когда появятся заказы
    "market": "Маркетплейс — продавцы и товары",
    "market_catalog": "Маркетплейс — категории",
    # Заказы маркетплейса и пункты выдачи (savdex/market/orders.py): в
    # админке пока только смотреть; суммы поддержке не видны (_DETAILS_HIDDEN)
    "market_orders": "Маркетплейс — заказы",
    # Склад маркетплейса (savdex/market/warehouse.py): заказ «в сборку»,
    # приёмка поставок, отгрузки в пункты, списания и инвентаризация —
    # только на своём складе (market_warehouse_staff)
    "market_stock": "Маркетплейс — склад и выдача",
    # Пункт выдачи: принять отгрузку, выдать заказ по коду, вернуть
    # невостребованные на склад — только в своём пункте
    "market_pickup": "Маркетплейс — пункт выдачи",
    # Касса маркетплейса (savdex/market/cash.py): балансы продавцов,
    # выплаты в два шага, реквизиты, ручная отметка возврата
    "market_cash": "Маркетплейс — касса и выплаты",
    "support": "Обращения в поддержку",
    "payments": "Счета и оплаты",
    "subscriptions": "Подписки",
    "refunds": "Возвраты и финансовые операции",
    "plans": "Тарифы",
    "promocodes": "Промокоды",
    "creditpacks": "Пакеты контактов",
    "finreports": "Финансовые отчёты",
    "content": "Страницы, новости, баннеры",
    "catalogs": "Справочники",
    "broadcasts": "Рассылки",
    "settings": "Настройки площадки",
    # Заставка «Технические работы» на сайте — отдельно от настроек:
    # закрыть сайт на обновление можно без доступа к реквизитам
    "maintenance": "Технические работы",
    "integrations": "Интеграции",
    "backups": "Выгрузка базы",
}

#: AdminAccess::LEVELS — каждый следующий включает предыдущий
_LEVELS: dict[str, tuple[str, ...]] = {
    "r": ("view",),
    "w": ("view", "create", "edit"),
    "m": ("view", "create", "edit", "moderate"),
    "f": ("view", "create", "edit", "moderate", "delete"),
}

#: AdminAccess::MATRIX. Суффикс «o» — только свои записи
_MATRIX: dict[str, dict[str, str]] = {
    "admin": {
        "users": "w", "audit": "r", "dashboard": "r",
        "companies": "w", "listings": "w", "tenders": "w", "ittasks": "w",
        "documents": "r", "resumes": "m", "reviews": "w", "complaints": "w",
        "leads": "w", "deals": "w", "contacts": "w", "tasks": "w", "communications": "w",
        # Этапы воронки: заводить, переименовывать, удалять
        "pipelines": "f",
        # База рассылок: заливать, писать, переносить в лиды, удалять мусор
        "prospects": "f",
        # Интеграции: ссылка для MEYOS — включить, выключить, новый ключ
        "integrations": "w",
        "support": "w",
        "content": "w", "catalogs": "w", "broadcasts": "r",
        "maintenance": "w",
        # Маркетплейс: проверка продавцов и товаров, дерево категорий
        "market": "m", "market_catalog": "w",
        # Заказы — смотреть; пункты выдачи — заводить и править
        "market_orders": "m",
        # Склад: сложные случаи и списания — подтверждает администратор
        # (ТЗ «Склад маркетплейса», решение 23.11 №7)
        "market_stock": "m",
    },
    "sales": {
        "companies": "r", "listings": "r", "tenders": "r",
        "leads": "wo", "deals": "wo", "contacts": "w",
        "tasks": "wo", "communications": "wo",
        # Потенциальные клиенты — общая база отдела, без «только свои»
        "prospects": "w",
        "promocodes": "w",
    },
    "supplier_manager": {
        "companies": "w", "listings": "r", "tenders": "r",
        "documents": "r",
        "leads": "w", "deals": "w", "contacts": "w",
        "tasks": "wo", "communications": "wo",
        "prospects": "w",
    },
    "buyer_manager": {
        "companies": "w", "listings": "r", "tenders": "w",
        "documents": "r",
        "leads": "w", "deals": "w", "contacts": "w",
        "tasks": "wo", "communications": "wo",
        "prospects": "w",
    },
    "moderator": {
        "companies": "m", "listings": "m", "tenders": "m", "ittasks": "m",
        "documents": "m", "resumes": "m", "reviews": "m", "complaints": "m",
        # Доски лидов и сделок — все, но только смотреть: переводить
        # карточки по этапам модератор не может, а телефонов, почт, сумм
        # и заметок не видит (_DETAILS_HIDDEN)
        "leads": "r", "deals": "r",
        "catalogs": "r",
        "maintenance": "w",
        # Маркетплейс: заявки продавцов и товары (ТЗ: модератор — без денег)
        "market": "m", "market_catalog": "r",
    },
    "finance": {
        # TODO: заказы маркетплейса (market_orders) финансам пока не выданы —
        # решение владельца; вернуться к нему с оплатой картой и сверкой
        # журнала денег (этап 2)
        "audit": "r", "companies": "r",
        "payments": "w", "subscriptions": "w", "refunds": "w",
        "plans": "r", "promocodes": "w", "creditpacks": "w", "finreports": "r",
    },
    "support": {
        "users": "r", "companies": "r", "listings": "r", "ittasks": "r",
        "resumes": "r", "reviews": "r", "complaints": "r",
        "contacts": "r", "tasks": "wo", "communications": "wo",
        "support": "w", "subscriptions": "r",
        "market": "r",
        # Заказы маркетплейса — смотреть, без сумм (_DETAILS_HIDDEN)
        "market_orders": "r",
    },
    "content_manager": {
        "content": "w", "catalogs": "w", "broadcasts": "r",
        "maintenance": "w",
        # Дерево категорий и характеристики витрины
        "market_catalog": "w",
    },
    "warehouse": {
        # Заказы — смотреть состав и статус, без сумм (_DETAILS_HIDDEN);
        # шаги заказа — правом market_stock.moderate (OrderAdmin)
        "market_orders": "r",
        "market_stock": "m",
    },
    "cashier": {
        # Только касса: ни правки заказов и остатков, ни модерации
        "market_cash": "m",
    },
    "pickup_point": {
        # Только свой пункт: его заказы (без сумм, кроме «к оплате при
        # получении») и отгрузки — раздел market_pickup
        "market_pickup": "m",
    },
    "liana": {
        # Только смотреть CRM: найти клиента, его лиды, сделки, задачи и
        # историю общения. Ни пользователей, ни денег, ни модерации, ни
        # выгрузок. Что из этого уходит за границу Узбекистана — решает
        # шлюз (персональные данные граждан не покидают страну)
        "companies": "r",
        "leads": "r", "deals": "r", "contacts": "r",
        "tasks": "r", "communications": "r",
        "prospects": "r",
    },
}  # fmt: skip

#: AdminAccess::EXTRAS — выгрузка и загрузка поимённо
_EXTRAS: dict[str, tuple[str, ...]] = {
    "admin": (
        "companies.export", "companies.import",
        "listings.export", "listings.import", "users.export",
        "tenders.export", "tenders.import",
        "reviews.import", "prospects.import",
    ),
    # Залить файл потенциальных клиентов — отделу продаж
    "sales": ("prospects.import",),
    "supplier_manager": ("prospects.import",),
    "buyer_manager": ("prospects.import",),
    "finance": ("payments.export", "subscriptions.export", "finreports.export"),
}  # fmt: skip


def all_abilities() -> list[str]:
    """AdminAccess::all(): все мыслимые права, раздел × действие."""
    return [f"{section}.{action}" for section in SECTIONS for action in ACTIONS]


def abilities_for(role: str | None) -> list[str]:
    """AdminAccess::abilitiesFor(): права роли; неизвестная — ничего."""
    if role in (SUPERADMIN, MEGAADMIN):
        return all_abilities()

    abilities: list[str] = []

    for section, level in _MATRIX.get(role or "", {}).items():
        abilities += [f"{section}.{action}" for action in _LEVELS.get(level.rstrip("o"), ())]

    return list(dict.fromkeys([*abilities, *_EXTRAS.get(role or "", ())]))


def scope_is_own(role: str | None, section: str) -> bool:
    """AdminAccess::scopeIsOwn(): видит ли роль в разделе только свои записи."""
    return _MATRIX.get(role or "", {}).get(section, "").endswith("o")


#: Разделы, где роль видит записи, но не подробности: имя, источник и
#: компанию — да; телефон, почту, суммы и заметки — нет. Модератору
#: доски лидов и сделок нужны, чтобы понимать, от кого пришёл контент, а
#: базу контактов клиентов видеть ему незачем (решение владельца,
#: 22 октября 2026; admin-roles.md §5.6). Такого в PHP не было — matrix
#: и parity-тест это не затрагивает
_DETAILS_HIDDEN: dict[str, frozenset[str]] = {
    MODERATOR: frozenset({"leads", "deals"}),
    # Поддержке заказы маркетплейса — состав и статус, без сумм
    # (docs/marketplace-security.md, раздел 4)
    "support": frozenset({"market_orders"}),
    # Складу — тоже без сумм: ему нужны состав, пункт выдачи и статус
    "warehouse": frozenset({"market_orders"}),
}


def details_hidden(role: str | None, section: str) -> bool:
    """Прячутся ли от роли телефоны, почты, суммы и заметки записей раздела."""
    return section in _DETAILS_HIDDEN.get(role or "", frozenset())


def _strings(value: Any) -> list[str]:  # noqa: ANN401
    """`array_filter((array) $value, 'is_string')` из PHP."""
    if value is None:
        return []

    items: Iterable[Any] = (
        value.values()
        if isinstance(value, Mapping)
        else (value if isinstance(value, list | tuple) else [value])
    )

    return [item for item in items if isinstance(item, str)]


@dataclass(frozen=True)
class Admin:
    """
    Сотрудник админки — то, что о нём нужно, чтобы решать про права.

    Читается из users заново на каждом запросе: снятая роль или
    блокировка действует сразу, а не когда истечёт вход.
    """

    id: int
    name: str
    email: str
    is_admin: bool
    role: str | None
    status: str
    permissions: Mapping[str, Any] = field(default_factory=dict)
    #: Отпечаток пароля для куки входа (bridge.stamp): сменили или
    #: сбросили пароль — прежние входы в админку недействительны
    stamp: str = ""

    @property
    def is_superadmin(self) -> bool:
        """Все права без исключения — суперадмин и мегаадмин."""
        return self.is_admin and self.role in (SUPERADMIN, MEGAADMIN)

    @property
    def is_megaadmin(self) -> bool:
        return self.is_admin and self.role == MEGAADMIN

    @property
    def role_label(self) -> str | None:
        """User::adminRoleLabel(): у не-администратора роли нет вовсе."""
        if not self.is_admin:
            return None

        return ROLES.get(self.role or "", "Роль не назначена")

    @property
    def enters_panel(self) -> bool:
        """Пускать ли в панель: служебной учётке туда незачем."""
        return self.role not in SERVICE_ROLES

    def abilities(self) -> list[str]:
        """User::adminAbilities(): роль плюс выданные лично, минус отозванные."""
        personal = [] if self.role in SERVICE_ROLES else _strings(self.permissions.get("grant"))
        granted = [*abilities_for(self.role), *personal]
        revoked = set(_strings(self.permissions.get("revoke")))

        return [a for a in dict.fromkeys(granted) if a not in revoked]

    def can(self, ability: str) -> bool:
        """User::hasAdminAbility(): заблокированный не может ничего."""
        if not self.is_admin or self.status != "active":
            return False

        if self.is_superadmin:
            return True

        return ability in self.abilities()

    def scope_is_own(self, section: str) -> bool:
        """User::adminScopeIsOwn()."""
        return not self.is_superadmin and scope_is_own(self.role, section)

    def sees_details(self, section: str) -> bool:
        """Видны ли телефоны, почты, суммы и заметки записей раздела."""
        return self.is_superadmin or not details_hidden(self.role, section)
