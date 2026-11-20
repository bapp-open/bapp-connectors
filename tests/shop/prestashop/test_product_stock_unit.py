"""Stocul produsului PrestaShop: webservice-ul il da in `quantity`, nu in `stock_quantity`."""
from bapp_connectors.providers.shop.prestashop.mappers import product_from_prestashop


def _product(**fields):
    return {"id": "519", "reference": "9618", "name": "Produs", "price": "10.000000", "active": "1", **fields}


def test_stock_read_from_quantity():
    # forma reala a raspunsului (sogest.ro, display=full): `quantity` + associations.stock_availables
    data = _product(quantity="11", associations={"stock_availables": [{"id": 558, "id_product_attribute": 0}]})
    assert product_from_prestashop(data).stock == 11


def test_zero_quantity_is_a_stock_not_missing():
    assert product_from_prestashop(_product(quantity="0")).stock == 0


def test_stock_quantity_still_wins_when_present():
    assert product_from_prestashop(_product(stock_quantity=4, quantity="11")).stock == 4


def test_no_stock_field_stays_unknown():
    assert product_from_prestashop(_product()).stock is None


def test_quantity_not_duplicated_in_extra():
    assert "quantity" not in product_from_prestashop(_product(quantity="11")).extra
