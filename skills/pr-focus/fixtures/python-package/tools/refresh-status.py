"""Refreshes the status line of an order."""


def refresh(order):
    return f"{order['id']}: {order['status']}"
