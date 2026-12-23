"""The stock of a small shop: how many pieces of each item are left."""


def remove(stock: dict[str, int], item: str, count: int) -> dict[str, int]:
    """The stock after `count` pieces of `item` left the shop. Raise when the stock holds fewer."""
    left = stock.get(item, 0) - count
    if left < 0:
        raise ValueError(f"the stock holds {stock.get(item, 0)} of {item}, fewer than {count}")
    return {**stock, item: left}
