# Capability report for the v1 and v2 Markdown corpora

The common test asks each tool for ranked Markdown pages using plain
query text. These three capabilities depend on interfaces, metadata or
permissions that the portable files do not establish. Record outcomes
separately for each adapter and version.

| Capability | What the shared inputs test | What needs a separate check | Status |
| --- | --- | --- | --- |
| Project scope | A question identifies an organization or project in plain text. | Use two isolated projects with overlapping terms and a native project filter. Check returned paths against the selected scope. | Unmeasured |
| Revision handling | Two ordinary pages describe different effective intervals. A question asks about a specific date. | Give the adapter native revision metadata and compare current, historical and superseded results with a fixed reference clock. | Unmeasured |
| Access control | Every file is synthetic and readable by every tool. | Use isolated identities and a restricted synthetic page. Check visibility in search results, counts, excerpts and direct opens. | Unmeasured |

For each check, record the tested version, settings, interface, fixture,
expected behavior and observed result. Keep unsupported operations distinct
from failed checks. A successful text match on a dated page demonstrates
retrieval of that page. It cannot establish native revision support or
authorization behavior.
