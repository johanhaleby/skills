export interface Order {
  id: string
  status: string
}

const orders = new Map<string, Order>()

/** The order with an id, or undefined. */
export function find(id: string): Order | undefined {
  return orders.get(id)
}

export function save(order: Order): void {
  orders.set(order.id, order)
}
