# Security Policy

## Supported Versions

| Version | Supported |
|---|---|
| `0.6.x` | Yes |
| `< 0.6.0` | No |

## Reporting a Vulnerability

Please report security vulnerabilities privately using **GitHub Private Vulnerability Reporting** on this repository:

1. Open https://github.com/garikipatideepak/syspilot/security
2. Select **Report a vulnerability**
3. Include a clear description, reproduction steps, affected endpoint or module, and potential impact.

Please **do not** open a public GitHub Issue for security vulnerabilities.

## Security & Privacy Model

SysPilot is designed as a **local, read-only Windows diagnostics tool**:

- Binds to `127.0.0.1` (loopback only) by default.
- Never terminates or suspends processes, disables startup entries, modifies Windows services/registry/firewall/DNS settings, deletes user files, scans ports, or captures packets.
- Uses fixed argument lists with `shell=False` and strict input validation for paths, hostnames, IPv4 addresses, query parameters, and process names.
- Omits process command-line arguments, environment variables, usernames, service account names, Wi-Fi SSIDs/BSSIDs, hardware serial numbers, and file contents.
- Applies strict HTTP security headers (`Content-Security-Policy: default-src 'self'`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`) and `textContent`-only DOM rendering.
- Uses parameterized SQLite queries (`data/syspilot.db`, gitignored and stored locally only).
- Makes no cloud API calls or external telemetry requests.

## Deployment Note

SysPilot has no authentication layer and is intended strictly for single-user local loopback (`127.0.0.1`) use. Do not expose it directly to untrusted networks or the public internet.
