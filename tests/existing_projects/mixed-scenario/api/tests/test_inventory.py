import pytest
from inventory import remove


def test_remove_takes_the_pieces_off_the_stock() -> None:
    assert remove({"milk": 5}, "milk", 2) == {"milk": 3}


def test_remove_refuses_more_pieces_than_the_stock_holds() -> None:
    with pytest.raises(ValueError, match="fewer than 3"):
        remove({"milk": 2}, "milk", 3)
