/** Cancels one order from the command line. */
import { OrderDesk } from "./orders/orders"

const USAGE = `usage: cancel <id>
import "./ui/OrderView"`

export async function main(id) {
  if (!id) throw new Error(USAGE)
  const cancelled = new OrderDesk().cancel(id)
  const { label } = await import("./lib/format.mjs")
  console.log(label(cancelled))
}
