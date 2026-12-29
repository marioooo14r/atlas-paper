# Reporting a safety issue

For an order-state problem, check paper TWS first. Stop the runner, block new entries with `python -m atlas halt` and inspect fills, positions, parents and attached exits. Only resume after reconciliation. A local halt does not cancel broker orders.

Use GitHub private vulnerability reporting if the repository has it enabled. Otherwise ask the maintainer for a private channel in a public issue without posting sensitive details. Never share credentials, account IDs, position screenshots or broker logs in an issue.

This project has no live account mode. A bypass of the account check, unexpected submission or duplicate execution is a safety defect. Include the version, operating system, Python version and minimal steps using an offline mock.
