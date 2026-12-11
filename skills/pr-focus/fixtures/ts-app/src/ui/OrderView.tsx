import { label, type Order } from "../lib"
import { isCancelled } from "../orders/orders.js"

/** Shows one order. */
export function OrderView({ order }: { order: Order }) {
  const help = "https://shop.example/help"
  return (
    <section>
      <h1>The shop's order</h1>
      <p>{label(order)}</p>
      {isCancelled(order) ? <em>Cancelled</em> : null}
      <a href={help}>Help</a>
    </section>
  )
}
