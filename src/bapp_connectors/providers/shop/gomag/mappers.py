"""
Gomag <-> DTO mappers.

Converts between raw Gomag API payloads and normalized framework DTOs.
This is the boundary between provider-specific data and the unified domain model.

IMPORTANT: The Gomag API returns products as a dict keyed by product ID,
not as a list. The normalization to list happens here.

Multilingual:
    Gomag write endpoints accept names/descriptions as ``{"ro": "...", "en": "..."}``.
    Read endpoints return a plain string (for the store's default language) unless
    ``view=<lang>`` is passed.  DTOs are single-language; the ``lang`` parameter on
    outbound helpers controls which language key is used when writing.
"""

from __future__ import annotations

import contextlib
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from bapp_connectors.core.dto import (
    Address,
    AttributeDefinition,
    AttributeValue,
    AWBLabel,
    BulkResult,
    Contact,
    Order,
    OrderItem,
    OrderStatus,
    PaginatedResult,
    PaymentStatus,
    PaymentType,
    Product,
    ProductCategory,
    ProductPhoto,
    ProductUpdate,
    ProviderMeta,
)
from bapp_connectors.providers.shop.notes import customer_note_from, staff_notes_from

if TYPE_CHECKING:
    from bapp_connectors.core.status_mapping import StatusMapper

DEFAULT_LANG = "ro"

#: Gomag reads and writes times on Romania's clock, without an offset.
GOMAG_TZ = ZoneInfo("Europe/Bucharest")

# ── Status mappings (defaults — tenants can override via connection config) ──

GOMAG_ORDER_STATUS_MAP: dict[str, OrderStatus] = {
    "Comanda NEW": OrderStatus.PENDING,
    "Comanda email": OrderStatus.PENDING,
    "Comanda telefonica": OrderStatus.PENDING,
    "Comanda in asteptare": OrderStatus.PENDING,
    "Comanda depozitata": OrderStatus.ACCEPTED,
    "Comanda depozit": OrderStatus.ACCEPTED,
    "In curs de procesare": OrderStatus.PROCESSING,
    "Comanda in curs de livrare": OrderStatus.SHIPPED,
    "Livrata": OrderStatus.DELIVERED,
    "Comanda incheiata": OrderStatus.DELIVERED,
    "Anulata": OrderStatus.CANCELLED,
    "Retur": OrderStatus.RETURNED,
    "Returnata": OrderStatus.RETURNED,
}

ORDER_STATUS_TO_GOMAG: dict[OrderStatus, str] = {
    OrderStatus.PENDING: "Comanda NEW",
    OrderStatus.ACCEPTED: "Comanda depozitata",
    OrderStatus.PROCESSING: "In curs de procesare",
    OrderStatus.SHIPPED: "Comanda in curs de livrare",
    OrderStatus.DELIVERED: "Livrata",
    OrderStatus.CANCELLED: "Anulata",
    OrderStatus.RETURNED: "Retur",
    OrderStatus.REFUNDED: "Retur",
}

GOMAG_PAYMENT_METHOD_MAP: dict[str, PaymentType] = {
    "Plata ramburs": PaymentType.CASH_ON_DELIVERY,
    "Ordin de Plata": PaymentType.BANK_TRANSFER,
    "Plata cu cardul": PaymentType.ONLINE_CARD,
    "Card online": PaymentType.ONLINE_CARD,
}

#: Merchants rename the methods ("Ordin de Plata (factura proforma sau plata cu cardul online)"),
#: so they are told apart by what the name contains. Order matters: the example above also says "card".
_PAYMENT_HINTS: tuple[tuple[str, PaymentType], ...] = (
    ("ramburs", PaymentType.CASH_ON_DELIVERY),
    ("ordin de plata", PaymentType.BANK_TRANSFER),
    ("card", PaymentType.ONLINE_CARD),
)

#: Gomag gives the country by its English name; the DTO wants the ISO code. Others pass through as they came.
_COUNTRY_CODES: dict[str, str] = {
    "romania": "RO", "austria": "AT", "belgium": "BE", "bulgaria": "BG", "croatia": "HR", "cyprus": "CY",
    "czech republic": "CZ", "denmark": "DK", "estonia": "EE", "finland": "FI", "france": "FR", "germany": "DE",
    "greece": "GR", "hungary": "HU", "ireland": "IE", "italy": "IT", "latvia": "LV", "lithuania": "LT",
    "luxembourg": "LU", "malta": "MT", "moldova": "MD", "netherlands": "NL", "poland": "PL", "portugal": "PT",
    "slovakia": "SK", "slovenia": "SI", "spain": "ES", "sweden": "SE", "united kingdom": "GB",
}


def _text(value) -> str:
    return str(value or "").strip()


def _decimal(value) -> Decimal:
    return Decimal(str(value or 0))


# ── Address / Contact mappers ──


def _map_address(section: dict) -> Address | None:
    street, city = _text(section.get("address")), _text(section.get("city"))
    if not street and not city:
        return None
    country = _text(section.get("country"))
    return Address(
        street=street,
        city=city,
        region=_text(section.get("region")),
        postal_code=_text(section.get("zipcode")),
        country=_COUNTRY_CODES.get(country.lower(), country),
    )


def _map_contact(section: dict) -> Contact | None:
    """`billing` or `shipping`. Every field may be null; `company` is a dict on billing, a string on shipping.

    `name` is "first last"; `extra` keeps the two parts, which cannot be told apart again once joined."""
    first_name, last_name = _text(section.get("firstname")), _text(section.get("lastname"))
    name = f"{first_name} {last_name}".strip()
    company = section.get("company")
    details = company if isinstance(company, dict) else {"name": company}
    company_name = _text(details.get("name"))
    if not name and not company_name:
        return None
    return Contact(
        name=name or company_name,
        company_name=company_name,
        vat_id=_text(details.get("code")),
        email=_text(section.get("email")).lower(),
        phone=_text(section.get("phone")),
        address=_map_address(section),
        extra={"first_name": first_name, "last_name": last_name},
    )


def _format_address(address: Address | None) -> str:
    if address is None:
        return ""
    parts = (address.street, address.city, address.region, address.postal_code, address.country)
    return ", ".join(part for part in parts if part)


# ── Order mappers ──


def _order_time(value) -> datetime | None:
    try:
        return datetime.strptime(_text(value), "%Y-%m-%d %H:%M:%S").replace(tzinfo=GOMAG_TZ)
    except ValueError:
        return None


def _order_status(raw_status: str, status_mapper: StatusMapper | None) -> OrderStatus:
    """The exact name first, then the default it starts with: merchants decorate them
    ("Comanda NEW!!!!", "LIVRATA - echipam")."""
    known = status_mapper.to_framework(raw_status, None) if status_mapper else GOMAG_ORDER_STATUS_MAP.get(raw_status)
    if known is not None:
        return known
    lowered = raw_status.lower()
    for name in sorted(GOMAG_ORDER_STATUS_MAP, key=len, reverse=True):
        if lowered.startswith(name.lower()):
            return GOMAG_ORDER_STATUS_MAP[name]
    return OrderStatus.PENDING


def _payment_type(payment: dict) -> PaymentType:
    if _text(payment.get("online")) == "1":  # "Netopia Payments" does not say "card"
        return PaymentType.ONLINE_CARD
    lowered = _text(payment.get("name")).lower()
    return next((kind for hint, kind in _PAYMENT_HINTS if hint in lowered), PaymentType.OTHER)


def _order_item(line: dict, currency: str) -> OrderItem:
    """Gomag's `price` includes VAT. As in every shop mapper, `unit_price` is net and
    `extra["subtotal"]` is the exact gross line total the customer paid."""
    gross, quantity = _decimal(line.get("price")), _decimal(line.get("quantity") or 1)
    tax_rate = _decimal(line["vat"]) if line.get("vat") not in (None, "") else None
    if line.get("priceNoVat") not in (None, ""):
        net = _decimal(line["priceNoVat"])
    else:
        net = (gross / (1 + (tax_rate or 0) / 100)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    product_id = _text(line.get("id"))
    return OrderItem(
        item_id=product_id,
        product_id=product_id,
        sku=_text(line.get("sku")),
        name=_text(line.get("name")),
        quantity=quantity,
        unit_price=net,
        currency=currency,
        tax_rate=tax_rate,
        extra={
            **{k: v for k, v in line.items() if k not in ("id", "sku", "name", "quantity")},
            "subtotal": str(gross * quantity),
        },
    )


def order_from_gomag(data: dict, *, status_mapper: StatusMapper | None = None, shop_url: str = "") -> Order:
    """Map a Gomag order to a normalized Order DTO.

    Shape and arithmetic measured on the live API (2026-12-28, 2,699 orders):
    ``total = sum(price * quantity) + delivery.total - sum(discounts.value)``, all including VAT.
    """
    currency = _text(data.get("currency")) or "RON"
    payment = data.get("payment") or {}
    delivery = data.get("delivery") or {}
    raw_items = data.get("items") or []
    if isinstance(raw_items, dict):
        raw_items = list(raw_items.values())

    shipping_lines = []
    if _decimal(delivery.get("total")):
        amount = _text(delivery["total"])
        shipping_lines.append({"method_title": _text(delivery.get("name")), "total_incl_vat": amount, "total": amount})
    discount_lines = [
        {"name": _text(row.get("name")), "total_incl_vat": _text(row.get("value"))}
        for row in data.get("discounts") or []
        if _decimal(row.get("value")) > 0
    ]

    raw_status = data.get("status") or ""
    status = _order_status(raw_status, status_mapper)
    paid = _text(payment.get("completed")) == "1" or status == OrderStatus.DELIVERED
    internal_id = _text(data.get("id"))
    order_id = _text(data.get("number")) or internal_id
    shipping = _map_contact(data.get("shipping") or {})
    shipping_address = _map_address(data.get("shipping") or {})

    return Order(
        order_id=order_id,
        external_id=internal_id or None,
        status=status,
        raw_status=raw_status,
        payment_status=PaymentStatus.PAID if paid else PaymentStatus.UNPAID,
        payment_type=_payment_type(payment),
        currency=currency,
        items=[_order_item(line, currency) for line in raw_items],
        billing=_map_contact(data.get("billing") or {}),
        shipping=shipping,
        shipping_address=shipping_address,
        delivery_address=_format_address(shipping_address),
        # masurat pe magazin viu (2026-10-07): `observation` e textul clientului, iar
        # `note` e istoricul de comentarii interne — {comment, user, time} — scrise de
        # oamenii din magazin. Sint doua lucruri diferite si merg in doua cimpuri.
        customer_note=customer_note_from(data, "observation"),
        internal_note=staff_notes_from(data.get("note")),
        total=_decimal(data.get("total")),
        created_at=_order_time(data.get("date")),
        updated_at=_order_time(data.get("updated")),
        external_url=f"{shop_url}/gomag/order/edit?order={internal_id}" if shop_url and internal_id else "",
        provider_meta=ProviderMeta(
            provider="gomag",
            raw_id=order_id,
            raw_payload=data,
            fetched_at=datetime.now(UTC),
        ),
        extra={
            **{k: v for k, v in data.items() if k not in ("id", "number", "items", "billing", "shipping", "total")},
            "shipping_lines": shipping_lines,
            "discount_lines": discount_lines,
        },
    )


def _normalize_gomag_list(response: dict | list, key: str = "") -> list[dict]:
    """
    Normalize Gomag API response to a list of dicts.

    Gomag returns products (and sometimes orders) as a dict keyed by ID
    instead of a list. This function handles both cases.
    """
    if isinstance(response, list):
        return response
    if isinstance(response, dict):
        # If there's a specific key, try extracting from it
        if key and key in response:
            data = response[key]
            if isinstance(data, list):
                return data
            if isinstance(data, dict):
                return list(data.values())
        # The response itself is a dict of items keyed by ID
        # Filter out metadata keys that aren't item dicts
        items = []
        for v in response.values():
            if isinstance(v, dict):
                items.append(v)
        return items
    return []


def orders_from_gomag(
    response: dict | list, page: int = 1, *, status_mapper: StatusMapper | None = None, shop_url: str = ""
) -> PaginatedResult[Order]:
    """Map a Gomag orders response to PaginatedResult[Order]."""
    # `orders` lipseste la {"error": "404", "message": ["NO DATA"]}, care vine cu HTTP 200
    rows = response.get("orders") or [] if isinstance(response, dict) else response
    raw_orders = list(rows.values()) if isinstance(rows, dict) else list(rows)
    orders = [order_from_gomag(o, status_mapper=status_mapper, shop_url=shop_url) for o in raw_orders]
    pages = int(response.get("pages") or 0) if isinstance(response, dict) else 0
    has_more = bool(raw_orders) and (page < pages if pages else len(raw_orders) >= 100)
    return PaginatedResult(
        items=orders,
        cursor=str(page + 1) if has_more else None,
        has_more=has_more,
        total=None,
    )


def order_to_gomag(order: Order) -> dict:
    """Map an Order DTO to a Gomag create-order payload."""
    payload: dict = {}
    if order.external_id:
        payload["reference"] = order.external_id
    if order.created_at:
        payload["date"] = order.created_at.strftime("%Y-%m-%d")
    if order.currency:
        payload["currency"] = order.currency
    if order.payment_type:
        # Reverse-lookup from the framework PaymentType to a Gomag string
        reverse_payment = {v: k for k, v in GOMAG_PAYMENT_METHOD_MAP.items()}
        payload["payment_method"] = reverse_payment.get(order.payment_type, "")
    if order.total:
        payload["total"] = str(order.total)

    # Billing contact
    if order.billing:
        parts = order.billing.name.split(" ", 1)
        payload["firstname"] = parts[0]
        payload["lastname"] = parts[1] if len(parts) > 1 else ""
        payload["email"] = order.billing.email
        payload["telephone"] = order.billing.phone
        payload["company"] = order.billing.company_name
        if order.billing.address:
            payload["payment_address_1"] = order.billing.address.street
            payload["payment_city"] = order.billing.address.city
            payload["payment_zone"] = order.billing.address.region
            payload["payment_postcode"] = order.billing.address.postal_code
            payload["payment_country"] = order.billing.address.country

    # Shipping contact
    if order.shipping:
        parts = order.shipping.name.split(" ", 1)
        payload["shipping_firstname"] = parts[0]
        payload["shipping_lastname"] = parts[1] if len(parts) > 1 else ""
        if order.shipping.address:
            payload["shipping_address_1"] = order.shipping.address.street
            payload["shipping_city"] = order.shipping.address.city
            payload["shipping_zone"] = order.shipping.address.region
            payload["shipping_postcode"] = order.shipping.address.postal_code
            payload["shipping_country"] = order.shipping.address.country

    # Line items
    if order.items:
        payload["products"] = [
            {
                "product_id": item.product_id,
                "product_name": item.name,
                "sku": item.sku,
                "quantity": int(item.quantity),
                "price": str(item.unit_price),
            }
            for item in order.items
        ]

    return payload


# ── Product mappers ──


def product_from_gomag(data: dict) -> Product:
    """Map a Gomag product response to a normalized Product DTO."""
    photos = []
    if image_url := data.get("image", ""):
        photos.append(ProductPhoto(url=image_url, position=0))

    price = None
    if raw_price := data.get("price"):
        with contextlib.suppress(Exception):
            price = Decimal(str(raw_price))

    categories = []
    if cat := data.get("category", ""):
        categories.append(str(cat))

    product_id = str(data.get("product_id") or data.get("id", ""))

    return Product(
        product_id=product_id,
        sku=data.get("sku", data.get("model", "")),
        name=data.get("name", ""),
        description=data.get("description", ""),
        price=price,
        currency="",  # Gomag doesn't return currency per product
        stock=int(data["stock"]) if data.get("stock") is not None else (int(data["quantity"]) if data.get("quantity") is not None else None),
        active=data.get("enabled", str(data.get("status", "1"))) not in ("0", False),
        categories=categories,
        photos=photos,
        provider_meta=ProviderMeta(
            provider="gomag",
            raw_id=str(data.get("product_id", "")),
            raw_payload=data,
            fetched_at=datetime.now(UTC),
        ),
        extra={
            k: v
            for k, v in data.items()
            if k
            not in (
                "product_id",
                "sku",
                "model",
                "name",
                "description",
                "price",
                "quantity",
                "status",
                "category",
                "image",
            )
        },
    )


def products_from_gomag(response: dict | list, page: int = 1) -> PaginatedResult[Product]:
    """Map a Gomag products response to PaginatedResult[Product].

    IMPORTANT: Gomag returns products as a dict keyed by product ID,
    not as a list. We normalize this here.
    """
    raw_products = _normalize_gomag_list(response, key="products")
    products = [product_from_gomag(p) for p in raw_products]
    has_more = len(raw_products) > 0 and len(raw_products) >= 100
    return PaginatedResult(
        items=products,
        cursor=str(page + 1) if has_more else None,
        has_more=has_more,
        total=None,
    )


# ── Outbound: Product → Gomag ──


def _multilang(value: str, lang: str = DEFAULT_LANG) -> dict[str, str]:
    """Wrap a plain string in Gomag's multilingual dict format."""
    return {lang: value}


def product_to_gomag(product: Product, *, lang: str = DEFAULT_LANG) -> dict:
    """Map a Product DTO to a Gomag create payload (single-item list element)."""
    payload: dict = {}
    if product.name:
        payload["name"] = _multilang(product.name, lang)
    if product.description:
        payload["description"] = _multilang(product.description, lang)
    if product.sku:
        payload["sku"] = product.sku
    if product.price is not None:
        payload["price"] = str(product.price)
    if product.stock is not None:
        payload["quantity"] = product.stock
    if product.active is not None:
        payload["status"] = "1" if product.active else "0"
    if product.category_ids:
        payload["category"] = product.category_ids
    elif product.categories:
        payload["category"] = product.categories
    if product.photos:
        payload["image"] = product.photos[0].url
    payload.update(product.extra)
    return payload


def product_update_to_gomag(update: ProductUpdate, *, lang: str = DEFAULT_LANG) -> dict:
    """Map a ProductUpdate DTO to a Gomag patch payload."""
    payload: dict = {"product_id": update.product_id}
    if update.sku is not None:
        payload["sku"] = update.sku
    if update.name is not None:
        payload["name"] = _multilang(update.name, lang)
    if update.description is not None:
        payload["description"] = _multilang(update.description, lang)
    if update.price is not None:
        payload["price"] = str(update.price)
    if update.stock is not None:
        payload["quantity"] = update.stock
    if update.active is not None:
        payload["status"] = "1" if update.active else "0"
    if update.categories is not None:
        payload["category"] = update.categories
    if update.photos is not None and update.photos:
        payload["image"] = update.photos[0].url
    payload.update(update.extra)
    return payload


def inventory_item_to_gomag(
    sku: str,
    *,
    price: Decimal | None = None,
    stock: int | None = None,
    special_price: Decimal | None = None,
) -> dict:
    """Build one entry of ``products`` for the ``/product/inventory/json`` bulk endpoint.

    The quantity goes under ``stock``: with ``quantity`` Gomag answers 200 and leaves the
    stock as it was (confirmed by Gomag support, 2026-10).
    """
    item: dict = {"sku": sku}
    if price is not None:
        item["price"] = str(price)
    if stock is not None:
        item["stock"] = stock
    if special_price is not None:
        item["special_price"] = str(special_price)
    return item


def bulk_updates_to_gomag(updates: list[ProductUpdate]) -> tuple[list[dict], BulkResult]:
    """Convert a list of ProductUpdate DTOs to Gomag inventory payloads.

    Returns the payload list and a pre-filled BulkResult (errors populated
    for items that cannot be mapped — e.g. missing SKU).
    """
    items: list[dict] = []
    errors: list[dict] = []
    for u in updates:
        sku = u.sku or u.product_id
        if not sku:
            errors.append({"product_id": u.product_id, "error": "No SKU available for inventory sync"})
            continue
        items.append(inventory_item_to_gomag(sku, price=u.price, stock=u.stock))
    return items, BulkResult(total=len(updates), succeeded=len(items), failed=len(errors), errors=errors)


# ── Category mappers ──


def _depth(parent) -> int:
    return int(parent.get("depth") or 0) if isinstance(parent, dict) else 0


def category_from_gomag(data: dict) -> ProductCategory:
    """Map a single Gomag category to a ProductCategory DTO."""
    cat_id = str(data.get("category_id") or data.get("id", ""))
    parents = data.get("parents", {})
    parent_id = None
    if isinstance(parents, dict) and parents:
        # every ancestor is listed; the direct parent is the deepest one (the last, when depth is missing)
        parent_id = str(max(enumerate(parents), key=lambda pair: (_depth(parents[pair[1]]), pair[0]))[1])
    elif data.get("parent_id"):
        parent_id = str(data["parent_id"])
    return ProductCategory(
        category_id=cat_id,
        name=data.get("name", ""),
        parent_id=parent_id,
        extra={
            k: v for k, v in data.items() if k not in ("category_id", "id", "name", "parent_id", "parents")
        },
    )


def categories_from_gomag(response: dict | list) -> list[ProductCategory]:
    """Map a Gomag categories response to a list of ProductCategory DTOs."""
    raw = _normalize_gomag_list(response, key="categories")
    return [category_from_gomag(c) for c in raw]


# ── AWB / Shipping mappers ──


def awb_from_gomag(data: dict) -> AWBLabel:
    """Map a Gomag AWB record to an AWBLabel DTO."""
    return AWBLabel(
        tracking_number=data.get("awb_number", data.get("awbNumber", "")),
        label_url=data.get("label_url", data.get("labelUrl", "")),
        extra={
            k: v
            for k, v in data.items()
            if k not in ("awb_number", "awbNumber", "label_url", "labelUrl")
        },
    )


def carrier_from_gomag(data: dict) -> dict:
    """Normalize a Gomag carrier record to a simple dict."""
    return {
        "carrier_id": str(data.get("carrier_id", data.get("carrierId", ""))),
        "name": data.get("name", ""),
        "extra": {
            k: v for k, v in data.items() if k not in ("carrier_id", "carrierId", "name")
        },
    }


def carriers_from_gomag(response: dict | list) -> list[dict]:
    """Map a Gomag carriers response to a list of carrier dicts."""
    raw = _normalize_gomag_list(response)
    return [carrier_from_gomag(c) for c in raw]


def awbs_from_gomag(response: dict | list) -> list[AWBLabel]:
    """Map a Gomag AWBs response to a list of AWBLabel DTOs."""
    raw = _normalize_gomag_list(response)
    return [awb_from_gomag(a) for a in raw]


# ── Attribute mappers ──


def attribute_from_gomag(data: dict) -> AttributeDefinition:
    """Map a Gomag attribute to an AttributeDefinition DTO."""
    values = []
    for v in data.get("values", []):
        name = v.get("name", "")
        if isinstance(name, dict):
            name = next(iter(name.values()), "")
        values.append(
            AttributeValue(
                value_id=str(v.get("id", v.get("value_id", ""))),
                name=name,
            )
        )

    attr_name = data.get("name", "")
    if isinstance(attr_name, dict):
        attr_name = next(iter(attr_name.values()), "")

    return AttributeDefinition(
        attribute_id=str(data.get("id", data.get("attribute_id", ""))),
        name=attr_name,
        attribute_type=data.get("type", "select"),
        values=values,
        extra={
            k: v
            for k, v in data.items()
            if k not in ("id", "attribute_id", "name", "type", "values")
        },
    )


def attributes_from_gomag(response: dict | list) -> list[AttributeDefinition]:
    """Map a Gomag attributes response to a list of AttributeDefinition DTOs."""
    raw = _normalize_gomag_list(response, key="attributes")
    return [attribute_from_gomag(a) for a in raw]


def attribute_to_gomag(attr: AttributeDefinition, *, lang: str = DEFAULT_LANG) -> dict:
    """Map an AttributeDefinition DTO to a Gomag create/update payload."""
    payload: dict = {}
    if attr.attribute_id:
        payload["id"] = attr.attribute_id
    if attr.name:
        payload["name"] = _multilang(attr.name, lang)
    if attr.attribute_type:
        payload["type"] = attr.attribute_type
    if attr.values:
        payload["values"] = [
            {"name": _multilang(v.name, lang)} for v in attr.values
        ]
    return payload


# ── Customer mappers ──


def customer_from_gomag(data: dict) -> Contact:
    """Map a Gomag customer record to a Contact DTO."""
    first = data.get("firstname", "").strip()
    last = data.get("lastname", "").strip()
    name = f"{first} {last}".strip()
    address = None
    street = data.get("address_1", "")
    if street or data.get("city"):
        address = Address(
            street=street,
            city=data.get("city", "").strip(),
            region=data.get("zone", "").strip(),
            postal_code=data.get("postcode", "").strip(),
            country=data.get("country", "").upper().strip(),
        )
    return Contact(
        name=name,
        company_name=data.get("company", "").strip(),
        email=data.get("email", "").lower().strip() if data.get("email") else "",
        phone=data.get("telephone", data.get("phone", "")).strip(),
        address=address,
        extra={
            k: v
            for k, v in data.items()
            if k
            not in (
                "firstname",
                "lastname",
                "company",
                "email",
                "telephone",
                "phone",
                "address_1",
                "city",
                "zone",
                "postcode",
                "country",
            )
        },
    )


def customers_from_gomag(response: dict | list) -> list[Contact]:
    """Map a Gomag customers response to a list of Contact DTOs."""
    raw = _normalize_gomag_list(response)
    return [customer_from_gomag(c) for c in raw]


# ── Payment method mappers ──


def payment_methods_from_gomag(response: dict | list) -> list[dict]:
    """Map a Gomag payment methods response to a list of dicts."""
    return _normalize_gomag_list(response)
