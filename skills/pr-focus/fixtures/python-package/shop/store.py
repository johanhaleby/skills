"""Keeps the orders of the shop in memory."""

ORDERS = {}


def find(order_id):
    """The order with an id, or None."""
    return ORDERS.get(order_id)


def save(order):
    ORDERS[order["id"]] = order
