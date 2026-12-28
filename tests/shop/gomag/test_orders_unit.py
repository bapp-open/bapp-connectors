"""Orders in the shape the live API returns (measured 2026-12-28; the customer data here is made up).

`billing` / `shipping` are nested, `price` INCLUDES VAT (`priceNoVat` is the net one), and
`total` = sum(price * quantity) + delivery.total - sum(discounts.value), checked on 2,699 orders.
"""

from copy import deepcopy
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from bapp_connectors.core.dto import OrderStatus, PaymentStatus, PaymentType
from bapp_connectors.providers.shop.gomag.adapter import GomagShopAdapter
from bapp_connectors.providers.shop.gomag.manifest import manifest
from bapp_connectors.providers.shop.gomag.mappers import order_from_gomag

ORDER = {
    "id": "71000", "number": "1420000", "date": "2026-12-23 09:05:50", "updated": "2026-12-23 13:48:15",
    "total": "254.00", "status": "Comanda depozit", "statusId": "33", "currency": "RON", "observation": "",
    "payment": {"name": "Ordin de Plata (factura proforma sau plata cu cardul online)", "online": "0", "completed": "0"},
    "delivery": {"name": "FAN Courier", "total": 20, "date": "0000-00-00 00:00:00", "lockerId": 0},
    "shipping": {"company": "", "firstname": "Ana", "lastname": "Test", "phone": None, "email": "ana@example.com",
                 "address": "Str. Lunga 1", "city": "Cluj-Napoca", "region": "Cluj", "country": "Romania", "zipcode": "400001"},
    "items": [{"id": "9666", "type": "product", "sku": "HB-50", "ean": "", "name": "Halat", "price": "72", "priceNoVat": "59.5",
               "baseprice": "79.86", "basepriceNoVat": "66", "vat": "21", "quantity": "2.00"},
              {"id": "9667", "type": "product", "sku": "MN-1", "ean": "", "name": "Manusi", "price": "141", "priceNoVat": "116.53",
               "vat": "21", "quantity": "1.00"}],
    "billing": {"company": {"name": "TEST SRL", "code": "RO123", "registrationNo": ""}, "firstname": "Ana", "lastname": "Test",
                "phone": None, "email": None, "address": "Bd. Mare 2", "city": "Cluj-Napoca", "region": "Cluj",
                "country": "Romania", "customerId": "5"},
    "discounts": [{"name": "Discount", "value": "51", "vat": "21", "voucher": "abc"}], "note": [],
}


def _order(**changes):
    return {**deepcopy(ORDER), **changes}


def test_the_line_price_is_net_and_the_gross_line_total_rides_along():
    item = order_from_gomag(ORDER).items[0]
    assert (item.product_id, item.sku, item.quantity) == ("9666", "HB-50", Decimal("2.00"))
    assert item.unit_price == Decimal("59.5")
    assert Decimal(item.extra["subtotal"]) == Decimal("144")
    assert item.tax_rate == Decimal("21")


def test_without_a_net_price_it_is_worked_out_from_the_rate():
    order = _order(items=[{"id": "1", "sku": "A", "name": "A", "price": "121", "vat": "21", "quantity": "1"}])
    assert order_from_gomag(order).items[0].unit_price == Decimal("100.0000")


def test_delivery_and_discounts_add_up_to_the_order_total():
    order = order_from_gomag(ORDER)
    shipping, discount = order.extra["shipping_lines"], order.extra["discount_lines"]
    assert shipping == [{"method_title": "FAN Courier", "total_incl_vat": "20", "total": "20"}]
    assert discount == [{"name": "Discount", "total_incl_vat": "51"}]
    lines = sum(Decimal(i.extra["subtotal"]) for i in order.items)
    assert lines + 20 - 51 == order.total == Decimal("254.00")


def test_free_delivery_makes_no_line():
    order = order_from_gomag(_order(delivery={"name": "Transport gratuit", "total": 0}))
    assert order.extra["shipping_lines"] == []


def test_addresses_and_contacts_come_from_the_nested_sections():
    order = order_from_gomag(ORDER)
    address = order.shipping.address
    assert (address.street, address.city, address.region, address.postal_code, address.country) == (
        "Str. Lunga 1", "Cluj-Napoca", "Cluj", "400001", "RO")
    assert order.shipping_address == address
    assert "Str. Lunga 1" in order.delivery_address and "Cluj-Napoca" in order.delivery_address
    assert (order.shipping.name, order.shipping.phone) == ("Ana Test", "")
    billing = order.billing
    assert (billing.company_name, billing.vat_id, billing.email, billing.address.street) == ("TEST SRL", "RO123", "", "Bd. Mare 2")


def test_a_private_buyer_has_no_company_section():
    billing = {**ORDER["billing"], "company": None}
    order = order_from_gomag(_order(billing=billing))
    assert (order.billing.company_name, order.billing.vat_id) == ("", "")


def test_contacts_keep_first_and_last_name_apart():
    person = {**ORDER["billing"], "company": None, "firstname": "Ana Maria", "lastname": "Pop Ionescu"}
    order = order_from_gomag(_order(billing=person, shipping={**person, "firstname": None}))
    assert order.billing.name == "Ana Maria Pop Ionescu"
    assert order.billing.extra == {"first_name": "Ana Maria", "last_name": "Pop Ionescu"}
    assert (order.shipping.name, order.shipping.extra) == ("Pop Ionescu", {"first_name": "", "last_name": "Pop Ionescu"})


def test_an_unknown_country_name_is_kept_as_it_came():
    order = order_from_gomag(_order(shipping={**ORDER["shipping"], "country": "Narnia"}))
    assert order.shipping.address.country == "Narnia"


def test_currency_and_times():
    order = order_from_gomag(_order(currency="EUR"))
    assert order.currency == "EUR" and order.items[0].currency == "EUR"
    # Gomag's clock is Romania's, without an offset: 09:05:50 in December is 07:05:50 UTC
    assert order.created_at.astimezone(UTC) == datetime(2026, 12, 23, 7, 5, 50, tzinfo=UTC)
    assert order.updated_at.astimezone(UTC) == datetime(2026, 12, 23, 11, 48, 15, tzinfo=UTC)


@pytest.mark.parametrize(("name", "online", "expected"), [
    ("Plata ramburs", "0", PaymentType.CASH_ON_DELIVERY),
    ("Numerar sau Ramburs", "0", PaymentType.CASH_ON_DELIVERY),
    ("Ordin de Plata (factura proforma sau plata cu cardul online)", "0", PaymentType.BANK_TRANSFER),
    ("Plata cu cardul online prin MobilPay (comision 0%)", "1", PaymentType.ONLINE_CARD),
    ("Netopia Payments", "1", PaymentType.ONLINE_CARD),
    ("Altceva", "0", PaymentType.OTHER),
])
def test_payment_type(name, online, expected):
    payment = {"name": name, "online": online, "completed": "0"}
    assert order_from_gomag(_order(payment=payment)).payment_type == expected


def test_payment_status_is_what_the_shop_recorded():
    paid = {**ORDER["payment"], "completed": "1"}
    assert order_from_gomag(ORDER).payment_status == PaymentStatus.UNPAID
    assert order_from_gomag(_order(payment=paid)).payment_status == PaymentStatus.PAID


@pytest.mark.parametrize(("raw", "expected"), [
    ("Comanda NEW!!!!!!!!!!", OrderStatus.PENDING), ("Comanda depozit", OrderStatus.ACCEPTED),
    ("LIVRATA - echipam", OrderStatus.DELIVERED), ("Comanda incheiata", OrderStatus.DELIVERED),
    ("Returnata", OrderStatus.RETURNED), ("Anulata", OrderStatus.CANCELLED),
    ("Livrate pe aviz - nefacturate", OrderStatus.PENDING), ("COLET REFUZAT", OrderStatus.PENDING),
])
def test_merchant_decorated_status_names(raw, expected):
    order = _adapter(FakeHttp([_order(status=raw)])).get_order("1420000")
    assert order.status == expected and order.raw_status == raw


# ── reading ──


class FakeHttp:
    def __init__(self, orders=(), pages=1):
        self.orders, self.pages, self.sent, self.auth = list(orders), pages, [], None

    def call(self, method, path, **kwargs):
        self.sent.append(dict(kwargs.get("params") or {}))
        return {"total": str(len(self.orders)), "pages": self.pages, "orders": {o["id"]: o for o in self.orders}}


def _adapter(http, **config):
    return GomagShopAdapter(credentials={"token": "t", "shop_site": "https://www.shop.ro/"}, http_client=http, config=config)


def test_since_asks_only_for_what_changed_in_romanian_time():
    http = FakeHttp([ORDER])
    _adapter(http).get_orders(since=datetime(2026, 12, 28, 10, 0, tzinfo=UTC))
    assert http.sent == [{"page": 1, "limit": 100, "updated": "2026-12-28 12:00:00"}]


def test_chosen_statuses_are_read_in_full_whatever_since_says():
    """An order can wait for days before the merchant moves it into the status to import, and one
    that failed to import must come back; the list is short, so it is always read whole."""
    http = FakeHttp([ORDER])
    _adapter(http, order_status_ids="33, 47").get_orders(since=datetime(2026, 12, 28, tzinfo=UTC))
    assert http.sent == [{"page": 1, "limit": 100, "statusIds": "33,47"}]


def test_a_status_filter_that_is_not_ids_is_refused_instead_of_importing_everything():
    with pytest.raises(ValueError, match="order_status_ids"):
        _adapter(FakeHttp([ORDER]), order_status_ids="Comanda depozit").get_orders()


def test_paging_follows_the_page_count():
    adapter = _adapter(FakeHttp([ORDER], pages=2))
    first = adapter.get_orders()
    assert first.has_more and first.cursor == "2"
    assert not adapter.get_orders(cursor="2").has_more


def test_an_empty_answer_has_no_orders():
    """`{"error": "404", "message": ["NO DATA"]}` arrives with HTTP 200."""
    class NoData(FakeHttp):
        def call(self, *a, **k):
            return {"error": "404", "message": ["NO DATA"]}
    assert _adapter(NoData()).get_orders().items == []


def test_the_order_links_to_the_shop_admin():
    order = _adapter(FakeHttp([ORDER])).get_orders().items[0]
    assert order.external_url == "https://www.shop.ro/gomag/order/edit?order=71000"


def test_the_shop_domain_is_the_endpoint():
    field = next(f for f in manifest.auth.required_fields if f.name == "shop_site")
    assert field.role == "endpoint"


def test_the_parent_of_a_category_is_its_deepest_ancestor():
    from bapp_connectors.providers.shop.gomag.mappers import category_from_gomag
    parents = {"7": {"id": "7", "depth": 2}, "1": {"id": "1", "depth": 1}}
    assert category_from_gomag({"id": "9", "name": "Bocanci", "parents": parents}).parent_id == "7"
    assert category_from_gomag({"id": "9", "name": "Bocanci", "parents": {"1": {}, "7": {}}}).parent_id == "7"
