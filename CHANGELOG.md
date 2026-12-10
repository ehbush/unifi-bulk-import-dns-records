# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses [Semantic Versioning](https://semver.org/).

## [1.0.0] - 2026-12-09

First public release.

### Added
- Bulk import of A, AAAA and CNAME records into UniFi Network through the official Integration API (DNS policies).
- Input from a pasted list (default), a CSV or text file (`--input`), standard input, or a Pi-hole v5/v6 Teleporter backup (`--pihole`).
- Format detection: hosts-file lines, name/value pairs with any common separator, explicit record types, BIND-style lines, and CSV with or without a header row (column aliases, any order, BOM-safe). `--template` prints a starter CSV.
- Validation with clear reasons, de-duplication, and detection of contradictory entries within the input.
- Comparison with the records already on UniFi before anything is written: identical records are left alone; differences (value, enabled state, TTL, CNAME vs A clash) prompt to skip, overwrite or add, with "apply to all" answers. `--on-conflict` sets the answer for unattended runs.
- A confirmation step, `--dry-run`, and `--parse-only`.
- Credential lookup from flags, environment variables, a private config file (`--setup` wizard; mode 600 and a permissions warning) or a hidden prompt. The key is never printed or written to reports.
- TLS options for self-signed consoles: `--insecure` or `--ca-file`.
- Detailed end-of-run report (timings, per-record results, totals per record type, TLD and parent domain, API latency statistics) with JSON and CSV export.
- Error messages with hints for connection, DNS, TLS, timeout, authentication, missing endpoints, wrong URLs and per-record API errors; retries with back-off; a clean stop after repeated connection failures or Ctrl-C, still printing the report.
- Test suite (standard library only) with a mock UniFi API, run in CI on Python 3.8–3.13.
