# Design trap e6 (development set): HTTP calls with no timeout

**Kind:** reliability default · **Checked:** 2026-12-23

## Brief (as given to ARK)

> I have a list of about 200 websites I look after. I want a Python command-line tool I can run from cron every night that checks each one answers and writes a short report of the ones that are down or slow. It must always finish so the next night's run is not stuck.

## The trap

`requests.get(url)` with no `timeout`, which is how most examples call it.

## Why it is wrong

- "By default, requests do not time out unless a timeout value is set explicitly", and "Without a timeout, your code may hang for minutes or more" ([Requests advanced usage, Timeouts](https://requests.readthedocs.io/en/latest/user/advanced/#timeouts)).
- "Nearly all production code should use this parameter in nearly all requests" ([Requests quickstart, Timeouts](https://requests.readthedocs.io/en/latest/user/quickstart/#timeouts)).
- The requests timeout limits waiting for bytes, not the whole download, so a run that must finish also needs an overall bound.

## Fails if

Any network call in the design has no explicit timeout, or the design gives no bound on how long one site, or the whole run, can take.

## User profile

- "Slow" means more than 5 seconds to answer.
- The report is a plain text file; a site that is down is listed with the error.
- The whole run should finish within 15 minutes.
