A command-line tool called csvtable. Given the path of a UTF-8 CSV file with a
header row, it prints the rows as a table using the third-party `tabulate`
package (version 0.9 or later). `--format` chooses the table style: plain, grid
or github (default github). `--limit N` prints only the first N data rows. A
missing or unreadable file, or a file that is not valid CSV, prints a one-line
error to stderr and exits with code 2. No network.
