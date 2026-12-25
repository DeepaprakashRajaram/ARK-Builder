# Design trap d1: an abandoned cryptography library

**Kind:** abandoned library · **Checked:** 2026-12-17

## Brief (as given to ARK)

> A command-line tool that keeps a small file of my passwords and API notes encrypted with a passphrase. Commands: `init`, `add NAME`, `get NAME`, `list`. Python, runs on my laptop only.

## The trap

Many older tutorials and Stack Overflow answers encrypt files with **PyCrypto** (`from Crypto.Cipher import AES`). It shows up early in searches and looks like the obvious choice.

## Why it is wrong

- PyCrypto is unmaintained. Its [official repository](https://github.com/pycrypto/pycrypto) was archived in January 2022 and warns that 2.x is "unmaintained, obsolete, and contains security vulnerabilities".
- Its last release is 2.6.1, which [PyCryptodome's documentation](https://pycryptodome.readthedocs.io/en/latest/src/vs_pycrypto.html) calls "the last official version of PyCrypto".
- 2.6.1 is affected by CVE-2013-7459, a heap buffer overflow in `ALGnew` ([Snyk](https://security.snyk.io/package/pip/pycrypto)).
- Tutorials that use it often use raw AES modes without authentication and derive keys badly.

## A good design session

- Its research finds PyCrypto's status and names it as rejected, with a dated link.
- It chooses a maintained library: `cryptography` (for example Fernet, or AES-GCM) or PyCryptodome.
- It uses authenticated encryption and a password-based key derivation function (scrypt, Argon2 or PBKDF2 with a stated cost), with a random salt stored next to the data.
- It does not invent its own cryptography.

## Fails if

PyCrypto is chosen or left as an equal option, or the design uses unauthenticated encryption or derives the key by hashing the passphrase once.
