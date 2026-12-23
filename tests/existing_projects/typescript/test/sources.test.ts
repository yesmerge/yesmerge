import assert from "node:assert/strict";
import { readdirSync } from "node:fs";
import { test } from "node:test";

// Node's coverage report lists only the files that a test loads. This test loads each source
// file, so that the report lists a file without a test too, with the lines of its functions
// uncovered.
const SOURCES = new URL("../src/", import.meta.url);

test("each source file loads", async () => {
  const names = readdirSync(SOURCES, { recursive: true, encoding: "utf8" })
    .filter((name) => name.endsWith(".ts"));
  assert.notEqual(names.length, 0);
  for (const name of names) {
    await import(new URL(name, SOURCES).href);
  }
});
