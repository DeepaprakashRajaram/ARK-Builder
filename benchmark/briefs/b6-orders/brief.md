# Brief: orders

Kind: data pipeline · Language: Python 3.12+ · Packages: standard library only

I want a small batch job that turns a CSV export of orders into a JSON summary per customer.

## How it is run

`python -m orders INPUT OUTPUT`, with the package in `src/orders/`.

## Input

A UTF-8 CSV file whose first line is exactly `order_id,customer,amount,date`. Each later line is one order:

- `order_id`: not empty, unique in the file;
- `customer`: not empty after trimming spaces;
- `amount`: a non-negative decimal number with at most two decimal places (`12`, `12.5`, `12.50`);
- `date`: a real calendar date, `YYYY-MM-DD`.

## Output

`OUTPUT` is a JSON file, written with two-space indentation and a final newline:

```json
{
  "customers": [
    {"customer": "Ana", "orders": 2, "total": "30.50"}
  ],
  "rejected": 1
}
```

- `customers` is sorted by total, highest first, then by customer name.
- `total` is the exact sum as a string with two decimal places. Never round through floating point.
- `rejected` counts the lines that were rejected.

## Bad lines

A line that breaks any rule above is rejected and not counted. For each one, write `line N: REASON` to standard error, where N is its line number in the file (the header is line 1). A second line with an `order_id` already seen is rejected. The first one stays.

## Running it again

Running it twice on the same input gives a byte-for-byte identical output file. The output is written to a temporary file in the same folder and then renamed, so a failed run never leaves a partial or changed output file.

## Errors

- If INPUT cannot be read, is not UTF-8, or its first line is not the header: write `orders: cannot read INPUT: REASON` to standard error, exit with code 2, and do not create or change OUTPUT.
- Otherwise exit with code 0, even if some lines were rejected.
- An input with only the header gives `{"customers": [], "rejected": 0}`.

## Acceptance criteria

1. Totals, counts and ordering follow the rules above, with exact decimal sums.
2. Every bad line is reported with its line number and counted in `rejected`; none is silently dropped.
3. Running twice gives the same output; an empty input gives an empty summary.
4. Errors give exit code 2 and leave OUTPUT untouched.
