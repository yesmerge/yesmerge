import { format } from "money";
import { total, type Line } from "./cart.ts";

export function receipt(lines: Line[]): string[] {
  const rows = lines.map((line) => `${line.quantity} x ${format(line.price)}`);
  return [...rows, `total ${format(total(lines))}`];
}
