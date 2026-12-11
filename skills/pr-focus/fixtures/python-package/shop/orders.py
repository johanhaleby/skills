"""Cancels orders."""
import store


# A cancelled order looks like {id: 1, status: "cancelled"}
def cancel_order(order_id):
    """Reads the order before anything changes, so a missing id fails with nothing to undo."""
    order = store.find(order_id)
    if order is None:
        raise KeyError(order_id)
    # { the stored order stays untouched, so a failed save leaves it as it was
    cancelled = {
        "id": order["id"],
        "status": "cancelled",
    }
    store.save(cancelled)
    return cancelled
# } end of cancelling


def describe(order):
    return {"label": f"{order['id']} {{{order['status']}}}"}
