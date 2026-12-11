import { OrderView } from "./OrderView"

it("renders", () => {
  expect(<OrderView order={{ id: "1", status: "new" }} />).toBeTruthy()
})
