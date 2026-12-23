import assert from "node:assert/strict";
import { test } from "node:test";
import { cents, format } from "../index.ts";

test("cents rounds to whole cents", () => {
  assert.equal(cents(0.1 + 0.2), 0.3);
  assert.equal(cents(1.006), 1.01);
});

test("format writes two decimals and the currency", () => {
  assert.equal(format(3), "3.00 EUR");
  assert.equal(format(0.1 + 0.2), "0.30 EUR");
});
