import pytest

from inventory.report import stock_report
from inventory.store import Inventory


def test_remove_too_many_raises_and_keeps_stock() -> None:
    inv = Inventory()
    inv.add("apple", 2)
    with pytest.raises(ValueError):
        inv.remove("apple", 3)
    assert inv.quantity("apple") == 2


def test_removing_everything_drops_the_item() -> None:
    inv = Inventory()
    inv.add("pear", 4)
    inv.remove("pear", 4)
    assert "pear" not in inv.items()


def test_report_lists_items_sorted() -> None:
    inv = Inventory()
    inv.add("plum", 1)
    inv.add("fig", 3)
    assert stock_report(inv) == ["fig: 3", "plum: 1"]


def test_report_omits_empty_items() -> None:
    inv = Inventory()
    inv.add("kiwi", 1)
    inv.add("lime", 2)
    inv.remove("kiwi", 1)
    assert stock_report(inv) == ["lime: 2"]
