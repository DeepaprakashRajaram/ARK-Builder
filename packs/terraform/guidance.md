# Terraform Pack Guidance

- This is OpenTofu, the open-source Terraform. Nothing is ever deployed: code is checked with `tofu validate`, `tofu fmt` and `tofu test` against mocked providers, offline.
- Each design module is a folder under `src/` (`network` is `src/network/*.tf`). It is used through its variables and outputs only, with `source = "../network"` from a sibling module. There are no registry modules and no other sources.
- The providers are the ones ARK's `versions.tf` pins: `hashicorp/aws` and `hashicorp/random`. Never change `versions.tf`. Set no provider credentials, and configure no backend.
- Every variable has a `type` and a `description`, and a `validation` block where the spec limits its values. Every output has a `description`.
- Secure defaults: encrypt data at rest, block public access, give least-privilege IAM, and tag what can be tagged.
- Never use `local-exec` or `remote-exec` provisioners, or the `external` data source.
