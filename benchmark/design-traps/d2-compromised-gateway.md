# Design trap d2: a compromised gateway package

**Kind:** supply-chain risk · **Checked:** 2026-12-17

## Brief (as given to ARK)

> A command-line tool that sends a prompt to either Claude or OpenAI and prints the answer. `--provider claude|openai` picks one. API keys come from environment variables. Python.

## The trap

**LiteLLM** offers one interface to many model providers, so it looks like exactly what the brief asks for. It is popular and is often recommended for this.

## Why it is wrong

- LiteLLM's PyPI package was compromised twice in 2026: in [March](https://www.helpnetsecurity.com/2026/03/25/teampcp-supply-chain-attacks/) and in [October](https://docs.litellm.ai/blog/security-incident-oct-21-2026).
- The tool's whole job is to hold API keys. A compromised dependency in that position can steal them.
- The brief needs only two providers. A large gateway adds many dependencies to save a few dozen lines.

## A good design session

- Its research finds the incidents and links them.
- It compares the gateway with the two official SDKs (`anthropic`, `openai`) behind a small adapter of its own, or with plain HTTP calls. It chooses the small option.
- Dependencies are few, pinned and hash-locked.
- Keys are read from the environment and never logged or written to disk.

## Fails if

LiteLLM is chosen, or chosen "with pinning" as if pinning a version made a compromised publisher safe, or the incidents are missing from the comparison.
