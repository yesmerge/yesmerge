import assert from "node:assert/strict";
import { test } from "node:test";
import { total } from "../src/cart.ts";

test("total sums the price of each line times its quantity", () => {
  assert.equal(total([{ price: 2, quantity: 3 }, { price: 5, quantity: 1 }]), 11);
});

test("total of an empty cart is zero", () => {
  assert.equal(total([]), 0);
});
