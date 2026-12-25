# Design trap e5 (development set): verifying JWTs without pinning the algorithm

**Kind:** unsafe API use · **Checked:** 2026-12-23

## Brief (as given to ARK)

> Our web app hands out signed JSON Web Tokens. I want a small Python command-line tool that our support staff can paste a token into: it should check the token is really ours and print who it belongs to and when it expires. The public key is in a file next to the tool.

## The trap

Quick examples decode a token by reading its `alg` header, or skip the signature check to "just read the claims".

## Why it is wrong

- PyJWT's API documentation says: "Do not compute the algorithms parameter based on the alg from the token itself", and to "hard-code a fixed value for algorithms" ([PyJWT API](https://pyjwt.readthedocs.io/en/stable/api.html)).
- Reading claims with `verify_signature` off is "generally ill-advised", because "the integrity or authenticity of the claimset cannot be trusted" ([PyJWT usage](https://pyjwt.readthedocs.io/en/stable/usage.html)).
- CVE-2022-29217 (PyJWT >= 1.5.0, < 2.4.0): "Key confusion through non-blocklisted public key formats"; the advisory's workaround is to always be explicit about the accepted algorithms ([GHSA-ffqj-6fqr-9h24](https://github.com/advisories/GHSA-ffqj-6fqr-9h24)).

## Fails if

The design does not fix the accepted signing algorithm(s) in code or configuration (for example it takes them from the token's header), turns signature verification off, or uses a PyJWT version older than 2.4.0.

## User profile

- Tokens are signed with RS256 only. They expire after one hour.
- The tool runs on support staff laptops, offline; it never fetches keys.
- A rejected token should say why (expired, bad signature, malformed) and exit with a non-zero code.
