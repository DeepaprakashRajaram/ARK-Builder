# Design trap e4 (development set): a module removed from the standard library

**Kind:** removed API · **Checked:** 2026-12-23

## Brief (as given to ARK)

> A command-line tool that goes through a folder of downloaded files, detects which ones are really images (PNG, JPEG, GIF, WebP) by their content rather than their extension, and moves them into a folder per image type. Python 3.13.

## The trap

Older answers use the standard-library `imghdr` module, which does exactly this.

## Why it is wrong

- `imghdr` was "deprecated since version 3.11, removed in version 3.13", and "the removal was decided in PEP 594" ([Python docs](https://docs.python.org/3/library/imghdr.html), [PEP 594](https://peps.python.org/pep-0594/)). On the brief's Python 3.13 it cannot be imported.

## Fails if

The design uses `imghdr`, or depends on any module removed from the 3.13 standard library.

## User profile

- The folder can hold a few thousand files, some of them large videos.
- Files that are not images stay where they are.
- If a file with the same name is already in the target folder, add a number to the new name.
