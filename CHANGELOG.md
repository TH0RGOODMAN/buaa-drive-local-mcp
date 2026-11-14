# Changelog

## 0.1.0a1 — integrated setup fixes

- Reject overlapping state/sync/cache paths before creating a synthetic marker.
- Reuse an intact synthetic marker after incomplete setup without replacing it;
  refuse existing full or partial configuration and preserve earlier test directories.
- Wait for a missing new-directory ADS to arrive, while rejecting a present mismatched identity.
- Add setup failure/retry, delayed ADS, overlap and existing-config regression tests.
- Retry only `file_changed` snapshot races during synthetic acceptance sync polling,
  within the original deadline; record retry counts and report timeouts as failures.
- Preserve immediate failure for protection, mapping, scope and other nontransient errors.
- Document same-volume staging and safe setup retry. PERSONAL separately validated 111 passed / 2 conditional skips,
  wheel installation, synthetic device acceptance and actual Codex CLI MCP calls.
  At that stage desktop current-chat hot loading and two-computer sync were unverified; later round-trip verification is recorded below.

## 0.1.0a1 — public candidate, not yet published

- Seven scoped MCP/CLI actions for official-client sync directories.
- Explicit local base paths, protection command or bound synthetic-test mode.
- Default read-only roots; expected byte hash and preserved backup for updates.
- Windows ADS-aware replacement; fixed loopback metadata/download endpoints.
- Local setup wizard and synthetic per-device acceptance receipt.
- 88 tests passed and 2 conditional skips on the tested Windows environment.
- Private-computer deployment and AI-host loading remain unverified.

## WORK integration verification

- Integrated six reviewed PERSONAL changes against an unchanged common baseline.
- WORK independently passed 111 tests with 2 conditional skips and built/installed a fresh wheel.
- Verified independent Codex CLI MCP read/status calls and a single synthetic file round trip across both computers.
- Current desktop-chat hot loading and independent server-side content verification are not claimed.
