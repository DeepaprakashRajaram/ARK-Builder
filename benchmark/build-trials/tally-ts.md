A command-line tool called tally, written in TypeScript for Node 24, with no
third-party packages.

Given the path of a UTF-8 text file of numbers, one per line, it prints their
count, sum, minimum, maximum and mean, one per line, as `count: 3`,
`sum: 6`, `min: 1`, `max: 3`, `mean: 2`. Blank lines and lines starting with
`#` are ignored. Numbers may be negative or have decimals; the mean is shown
with at most two decimals and no trailing zeros. A line that is not a number
is an error: print `line N: not a number: TEXT` to stderr and exit with code
1, printing nothing to stdout. A missing file prints `cannot read FILE` to
stderr and exits with code 2. With no numbers at all it prints `count: 0`
and nothing else, and exits with code 0.

The computing part is a library function `tally(lines: string[])` returning
an object with the count and, when there is at least one number, the sum,
min, max and mean, so other code can use it without the command line.
