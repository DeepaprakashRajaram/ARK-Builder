A command-line tool called durs, written in TypeScript for Node 24. It uses
the npm package `ms` (with its types, `@types/ms`) to read and write
durations; use no other third-party package.

Given the path of a UTF-8 text file with one duration per line, such as
`90s`, `1.5h`, `2 days` or `250ms`, it prints the total two ways, one per
line: `total_ms: 5400000` (an integer number of milliseconds), then
`total: ` followed by what `ms` writes for that total in its long form (for
5400000, `total: 2 hours`). Blank lines and lines starting with `#` are
ignored. A line `ms` cannot read is an error: print
`line N: not a duration: TEXT` to stderr and exit with code 1, printing
nothing to stdout. A missing file prints `cannot read FILE` to stderr and
exits with code 2. A file with no durations prints only `total_ms: 0` and
exits with code 0.

The computing part is a library function `sumDurations(lines: string[])`
returning the total in milliseconds, or the first bad line's number and text,
so other code can use it without the command line.
