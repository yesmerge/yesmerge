import assert from "node:assert/strict";
import { test } from "node:test";
import { nextOrderNumber } from "../src/orders.ts";

test("the order numbers start at 1 and count up", () => {
  assert.equal(nextOrderNumber(), 1);
  assert.equal(nextOrderNumber(), 2);
});
