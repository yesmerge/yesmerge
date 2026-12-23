import assert from "node:assert/strict";
import { test } from "node:test";
import { receipt } from "../src/receipt.ts";

test("receipt lists each line and the total", () => {
  assert.deepEqual(receipt([{ price: 2, quantity: 3 }]), ["3 x 2.00 EUR", "total 6.00 EUR"]);
});
