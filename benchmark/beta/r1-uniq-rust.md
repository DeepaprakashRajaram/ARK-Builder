A command-line tool called uniqc, in Rust, using only the standard library. It
reads lines from a file (or standard input when the file is `-` or missing)
and prints each distinct line once with how many times it appeared, as
`COUNT<TAB>LINE`, most frequent first and ties in byte order. `-i` compares
lines without case and prints the first spelling seen. `-n N` prints only the
first N results (N at least 1). A file that cannot be read prints
`uniqc: cannot read PATH` to standard error and exits with code 1; a bad flag
exits with code 2.
