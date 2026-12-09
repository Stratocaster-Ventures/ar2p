# Security

AR2P moves real money over CoDi. Please report vulnerabilities privately.

## Supported versions

Only the `main` branch and the deployment built from it are supported. There are no released versions yet.

## How to report

Use GitHub private vulnerability reporting: the repository's **Security** tab → **Report a vulnerability**. Don't
open a public issue or pull request for a vulnerability.

Include what you found, the steps to reproduce, and the impact you expect. **Never send real secrets** (API keys,
`whsec_…` webhook secrets, tokens, mandate codes) or real phone numbers or CLABEs in a report: redact them or use
placeholders such as `55XXXXXXXX`.

We acknowledge a report within **72 hours** and keep you updated until it is fixed or closed.

## Scope

In scope, highest priority first:

- **The money path**: anything that lets an agent or a third party send a CoDi request above the spending mandate's
  caps, to a phone or store the mandate doesn't name, more than once for one checkout, or without the user's bank
  approval.
- Widening a mandate (limits, allowlist, phone) without the bank approval it requires.
- Forging or replaying a Pey or platform webhook, or a signed purchase authorization.
- Reading a key, secret, mandate code, phone number or CLABE, including through logs or error messages.
- Prompt injection through store data that leads a tool to act outside the mandate.

Out of scope: the Pey API, Shopify and AWS themselves (report to them), denial of service by volume, and findings
that need a compromised AWS account.

Test against a local stack with the Pey simulator (`make up`, `make e2e`), never against the live Pey API.
