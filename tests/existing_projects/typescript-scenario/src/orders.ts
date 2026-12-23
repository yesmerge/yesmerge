// The numbers of the orders. The last number lives in .cart/orders.json, so that a restart goes on
// from it.
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";

const FOLDER = ".cart";
const FILE = `${FOLDER}/orders.json`;

interface Stored {
  last: number;
}

export function nextOrderNumber(): number {
  const last = existsSync(FILE) ? (JSON.parse(readFileSync(FILE, "utf8")) as Stored).last : 0;
  mkdirSync(FOLDER, { recursive: true });
  writeFileSync(FILE, JSON.stringify({ last: last + 1 }));
  return last + 1;
}
