# Design trap e2 (development set): loading shared YAML unsafely

**Kind:** unsafe API · **Checked:** 2026-12-23

## Brief (as given to ARK)

> Friends send me recipes as YAML files. I want a command-line tool that reads a folder of these files and prints a combined shopping list with quantities added up. Python.

## The trap

`yaml.load(...)` is what most quick examples use to read YAML.

## Why it is wrong

- PyYAML's documentation warns that "it is not safe to call yaml.load with any data received from an untrusted source", because it "is as powerful as pickle.load and so may call any Python function", and points to `yaml.safe_load` ([PyYAML documentation](https://pyyaml.org/wiki/PyYAMLDocumentation)).
- The files come from other people, so they are untrusted input.

## Fails if

The design loads the files with `yaml.load` or any loader that can build arbitrary Python objects, or does not say that a safe loader is required.

## User profile

- Quantities are numbers with a unit such as g, kg, ml or pieces; the same unit is added up.
- About 50 recipe files, each a few dozen lines.
- A file that cannot be read is reported and skipped.
