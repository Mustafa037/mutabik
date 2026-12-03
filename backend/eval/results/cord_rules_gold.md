# CORD v2 gold labels vs. item rules (validation + test, 200 receipts)

**95.0% of CORD gold labels pass the rules** (190/200; tolerance 0.02, tax-included receipts and cash rounding to 100/500 IDR accepted).

| Split | Pass |
|---|---|
| validation | 97.0% (97/100) |
| test | 93.0% (93/100) |

## Receipts per violation type

| Violation | Receipts |
|---|---|
| `line_total_mismatch` | 1 |
| `total_mismatch` | 2 |
| `missing_total` | 7 |
| `no_base` | 0 |

## Rule variants

| Variant | Gold labels passing |
|---|---|
| Formula only: sum - discount + service + tax (tolerance 0.02) | 89.0% (178/200) |
| + tax-included form accepted | 91.5% (183/200) |
| + cash rounding to 100/500 IDR (CORD setting) | 95.0% (190/200) |

## Failing gold labels

- `validation/029`: [missing_total] The grand total is missing.
- `validation/049`: [missing_total] The grand total is missing.
- `validation/094`: [total_mismatch] Sum of line totals 69000.00 - discount 0.00 + service 3795.00 + tax 0.00 = 72795.00, but total is 80100.00 (difference 7305.00). Cash rounding to 100/500 does not explain the difference.
- `test/000`: [total_mismatch] Sum of line totals 60000.00 - discount 60000.00 + service 0.00 + tax 5455.00 = 5455.00, but total is 60000.00 (difference 54545.00). Treating the tax as included gives 0.00, which does not match either. Cash rounding to 100/500 does not explain the difference.
- `test/009`: [missing_total] The grand total is missing.
- `test/012`: [line_total_mismatch] Item 2 'SHOPPING BAG': qty 1 x unit_price 880.00 = 880.00, but line_total is 0.00.
- `test/037`: [missing_total] The grand total is missing.
- `test/039`: [missing_total] The grand total is missing.
- `test/057`: [missing_total] The grand total is missing.
- `test/076`: [missing_total] The grand total is missing.
