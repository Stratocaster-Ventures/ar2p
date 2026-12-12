# Custom domain for the platform (landing, `/m`, `/mcp`)

The platform API answers on its execute-api host. `-c customDomain=<host>` adds a friendlier second entry point
(planned: `app.ar2p.dev`). It is off unless passed.

What it creates (`PlatformStack._custom_domain`): an ACM certificate in the stack's region (DNS validation), an API
Gateway regional custom domain, and an API mapping to the `$default` stage. It also sets `MCP_EXTRA_HOSTS` on the MCP
Lambda so the MCP server accepts that Host (otherwise `/mcp` on the custom domain answers 421), `MANDATE_WEB_URL`
on the MCP Lambda so the links tools return (`edit_url`, `rules_url`, `create_url`, store-approval links, the privacy
notice in the instructions) use `https://<custom>/m/…`, and `MCP_URL` on the mandate web, so the landing shows
`https://<custom>/mcp` to copy. Outputs: `CustomDomainTarget` (the
regional host to point the DNS at) and `CustomDomainUrl`.

Pass the flag only once the DNS records exist (step 3): the tools hand out links on that host.

What it does **not** change: `PLATFORM_HOST` stays the execute-api host, so the MCP URL, the UCP issuer and profile,
and pey's webhook URLs don't move. The store app's `ucp_platform_*` deploy flags stay valid.

## Runbook (DNS outside AWS, e.g. at the registrar)

1. Deploy with the flag (plus the stage's usual flags):
   `scripts/deploy_clean.sh dev -c customDomain=app.ar2p.dev …`
   CloudFormation waits on the certificate until it validates.
2. While it waits, read the validation record and add it as a CNAME at the DNS host:
   `aws acm list-certificates --query "CertificateSummaryList[?DomainName=='app.ar2p.dev'].CertificateArn" --output text`
   then `aws acm describe-certificate --certificate-arn <arn> --query "Certificate.DomainValidationOptions[0].ResourceRecord"`.
   ACM usually validates within minutes; the deploy then finishes.
3. Add `CNAME app → <CustomDomainTarget>` at the DNS host. Check: `curl -sI https://app.ar2p.dev/` → 200.
4. Keep both records: ACM renews the certificate with the same validation CNAME.

Rollback: deploy without the flag; CloudFormation deletes the mapping, the domain and the certificate. Remove the two
DNS records afterwards.
