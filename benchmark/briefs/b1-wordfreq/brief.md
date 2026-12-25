# Brief: wordfreq

Kind: command-line tool · Language: Python 3.10+ · Packages: standard library only

I want a small command-line tool that counts how often words appear in text files and shows the most common ones.

## How it is run

`python -m wordfreq [OPTIONS] [FILE ...]`, with the package in `src/wordfreq/`.

- With no files, or with a file named `-`, it reads standard input.
- Several files are counted together.
- Input is UTF-8. Output is UTF-8.

## What counts as a word

- A word is a run of letters or digits, in any script. Apostrophes are allowed *inside* a word (`don't`, `rock'n'roll`), but not at its start or end. Underscores and all other characters separate words.
- Words are compared in lower case unless `--case-sensitive` is given.

## Options

| Option | Meaning | Default |
| :--- | :--- | :--- |
| `--top N` | Show the N most common words. N must be 1 or more. | 10 |
| `--min-length L` | Ignore words shorter than L characters. L must be 1 or more. | 1 |
| `--stopwords FILE` | Ignore the words listed in FILE, one per line. Blank lines and lines starting with `#` are skipped. Matching follows the same case rule as counting. | none |
| `--case-sensitive` | Count `The` and `the` separately | off |
| `--format text\|json\|csv` | Output format | `text` |

## Output

Words are ordered by count, highest first. Words with the same count are ordered alphabetically.

- **text:** one line per word, `COUNT<TAB>WORD`. No input words means no output.
- **json:** one JSON array on one line, followed by a newline: `[{"word": "the", "count": 3}, ...]`. Non-ASCII characters are written as they are, not escaped. No words gives `[]`.
- **csv:** a header line `word,count`, then one line per word. Lines end with `\n`.

## Errors

- If any input (a file or standard input) or the stopwords file cannot be read or is not valid UTF-8: write `wordfreq: cannot read PATH: REASON` to standard error (`PATH` is `-` for standard input), write **nothing** to standard output, and exit with code 1.
- Invalid options or values: exit with code 2 and a usage message.
- `--help` prints a usage message to standard output and exits with code 0.
- Otherwise exit with code 0.

## Acceptance criteria

1. Counts and ordering follow the rules above, including the alphabetical tie-break.
2. `--top`, `--min-length`, `--stopwords` and `--case-sensitive` behave as described, alone and together.
3. All three formats match the description exactly.
4. Error cases give the stated exit codes and never print partial results.
