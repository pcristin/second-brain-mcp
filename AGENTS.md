# Contributing to Second Brain

Work on a topic branch and open a pull request against `main`. Follow
[CONTRIBUTING.md](CONTRIBUTING.md) for tests and privacy checks.

## Code Review Rules

### Protect private data

Flag changes that expose vault content, credentials or private paths in
logs, CI output, examples or public artifacts. Describe the exposure without
quoting the private value. Reproduce issues with synthetic data.

### Check permissions

Compare MCP tool annotations with the effects of the handler. Verify that
read-only installations still reject writes and that operations which can
replace or delete data retain their safeguards.

### Preserve evidence

For changes to writes, backups or recovery, check what happens on retry and
after an interrupted operation. Flag lost content, duplicate writes and
receipts that claim success before the change is durable.
