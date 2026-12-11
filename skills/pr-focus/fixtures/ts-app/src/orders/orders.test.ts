import { cancelOrder } from "./orders"

it("refuses a missing order", () => {
  expect(() => cancelOrder("missing")).toThrow()
})
