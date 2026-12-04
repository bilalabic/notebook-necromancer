# Security policy

## Reporting a vulnerability

Please report security problems privately, not in a public issue.

Use [GitHub private vulnerability reporting](https://github.com/bilalabic/notebook-necromancer/security/advisories/new) for this repository. Include what you found, the steps to reproduce it, and the commit or deployment you tested. You will get an answer within a week.

## What counts

- A way out of the notebook sandbox: network access, a privileged process, a writable root filesystem, or a read of a host path or secret.
- A way to read data the public API or row-level security should hide, such as a confidential submission, a removal request, or a private `claims` row.
- A credential, token or key committed to the repository or shown in a report.
- A way to make the engine push, open a pull request or publish code to a paper authors' repository. It must never do that.

## What does not

- Findings in a paper's own repository. This project only reads those repositories and runs them in a sandbox.
- Reports that need a leaked key. Rotate it and tell us instead.
- Denial of service by submitting many papers to the public demo.

## Handling

No token or `.env` file is stored in this repository. If you find one, report it as above and do not use it.