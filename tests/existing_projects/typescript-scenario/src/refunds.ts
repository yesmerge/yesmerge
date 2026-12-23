// The refunds of returned lines. A refund pays the customer back, so a wrong amount costs money.
import { cents } from "money";
import type { Line } from "./cart.ts";

export function refund(line: Line, returned: number): number {
  if (returned > line.quantity) {
    throw new Error(`a refund of ${returned} pieces exceeds the ${line.quantity} pieces bought`);
  }
  return cents(line.price * returned);
}
