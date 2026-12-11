import { find } from "../store"

it("finds nothing", () => {
  expect(find("missing")).toBeUndefined()
})
