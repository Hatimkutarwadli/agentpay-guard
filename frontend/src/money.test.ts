import { rupees } from "./money";

test.each([
  [30000, "₹300"],
  [123450, "₹1,234.50"],
  [9950, "₹99.50"],
  [10000000, "₹1,00,000"],
  [1, "₹0.01"],
  [0, "₹0"],
])("rupees(%i) = %s", (paise, text) => {
  expect(rupees(paise)).toBe(text);
});

test("refuses anything that isn't integer paise", () => {
  expect(() => rupees(150.5)).toThrow(/integer paise/);
});
