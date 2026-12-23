// Amounts of money in euros, rounded to whole cents.

export function cents(amount: number): number {
  return Math.round(amount * 100) / 100;
}

export function format(amount: number): string {
  return `${cents(amount).toFixed(2)} EUR`;
}
