import {
  find,
  save,
  type Order,
} from "@lib/store"

// import { label } from "../lib/format.mjs"
const HINT = 'import { label } from "../lib/format.mjs" }'

// A cancelled order looks like {id: "1", status: "cancelled"}
/**
 * Reads the order before anything changes, so a missing id fails with nothing to undo.
 */
export function cancelOrder(id: string): Order {
  const order = find(id)
  if (!order) {
    throw new Error(`no order {${id}} at https://shop.example/orders/${id}`)
  }
  // { the stored order stays untouched, so a failed save leaves it as it was
  const cancelled = {
    ...order,
    status: "cancelled",
  }
  save(cancelled)
  return cancelled
}
// } end of cancelling

export const isCancelled = (order: Order) => /^cancel{1,2}ed$/.test(order.status)

export class OrderDesk {
  private count = 0

  cancel(id: string) {
    this.count += 1
    return cancelOrder(id)
  }

  total = () => this.count
}
