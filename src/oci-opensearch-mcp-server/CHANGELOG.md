# Changelog

## Unreleased

## 1.1.0

### Changed

- Upgraded the MCP runtime to FastMCP 4.2.2. Tool listings now include display titles.
- Updated the locked dnspython dependency to 2.9.2.

## 1.0.3

### Security

- Updated locked multidict to 6.9.1; updated locked AnyIO to 4.15.1; updated locked PyJWT to 2.15.1 and urllib3 to 2.8.0; updated `cryptography` to 50.0.2 to prevent PKCS#7 EnvelopedData decryption from exposing a Bleichenbacher oracle through distinguishable errors and timing (CVE-2026-69247).

## 1.0.2

### Changed

- Excluded development artifacts, local configuration, and container build files from source-distribution packages.

## 1.0.1

### Changed

- Updated dependency locks for FastMCP 3.4.5, OCI SDK 2.182.1, and refreshed authentication-related transitive packages.
