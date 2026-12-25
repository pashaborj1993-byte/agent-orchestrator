/** Small amounts matter here: one task often costs less than a cent. */
export function usd(n: number): string {
  return n > 0 && n < 0.1 ? `$${n.toFixed(4)}` : `$${n.toFixed(2)}`;
}
