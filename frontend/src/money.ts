// Money arrives from the API as integer paise (CLAUDE.md rule 2). This is the ONLY place it
// becomes rupees, and only for display: the dashboard never does arithmetic on money except
// summing integer paise.
const whole = new Intl.NumberFormat("en-IN", {
  style: "currency",
  currency: "INR",
  minimumFractionDigits: 0,
  maximumFractionDigits: 0,
});
const withPaise = new Intl.NumberFormat("en-IN", {
  style: "currency",
  currency: "INR",
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});

/** 30000 → "₹300", 123450 → "₹1,234.50", 10000000 → "₹1,00,000" (Indian grouping). */
export function rupees(paise: number): string {
  if (!Number.isInteger(paise)) throw new Error(`amount must be integer paise, got ${paise}`);
  return paise % 100 === 0 ? whole.format(paise / 100) : withPaise.format(paise / 100);
}
