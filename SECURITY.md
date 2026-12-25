# Security Policy

## Supported Versions

| Version | Supported          |
|---------|--------------------|
| 3.0.x   | Yes                |
| < 3.0   | No                 |

Only the latest 3.0.x release receives security updates. If you are running an older version, please upgrade before reporting.

---

## Reporting a Vulnerability

If you discover a security vulnerability in Frostflow, please report it responsibly.

### How to Report

- **Email**: Send a detailed report to **security@cipherforces.com**.
- **GitHub Security Advisory**: Open a private security advisory at [github.com/dbeglaryan/frostflow/security/advisories/new](https://github.com/dbeglaryan/frostflow/security/advisories/new).

**Do not open a public issue for security vulnerabilities.** Public disclosure before a fix is available puts all users at risk.

### What to Include

- A clear description of the vulnerability and its potential impact.
- Steps to reproduce, including any specific URLs, inputs, or configurations required.
- Your Frostflow version and operating system.
- Any proof-of-concept code or screenshots, if applicable.

### Response Timeline

| Stage                  | Timeframe       |
|------------------------|-----------------|
| Acknowledgment         | Within 48 hours |
| Initial assessment     | Within 7 days   |
| Fix or mitigation plan | Within 30 days  |
| Public disclosure      | After fix ships  |

We will keep you informed throughout the process and credit you in the release notes unless you prefer to remain anonymous.

---

## Vulnerability vs. Bug

**Security vulnerability**: An issue that could allow an attacker to compromise the confidentiality, integrity, or availability of the application or user data. Examples:

- Remote code execution through crafted URLs or filenames
- Command injection via post-download hooks
- Path traversal in download destinations
- Credential leakage (cookies, tokens) in logs or error messages
- Bypass of SSL certificate verification in unintended ways

**Regular bug**: Functional issues that do not have a security impact. Examples:

- Download fails on a specific URL
- Progress bar displays incorrect percentage
- UI rendering glitches
- CLI flag not working as documented

Regular bugs should be reported through the standard [issue tracker](https://github.com/dbeglaryan/frostflow/issues).

---

## Security Best Practices for Users

- Keep Frostflow updated to the latest version.
- Review post-download hook commands before adding them to your configuration.
- Use proxy settings and cookie files carefully -- avoid storing credentials in plain text where possible.
- The REST API server listens on `127.0.0.1` and needs a token on every request. If you pass `--host` to let other devices in, use it only on a network you trust: the traffic is not encrypted.
- Anyone who can read `~/.frostflow/api_token` can use the server. Delete the file and restart to get a new token.
- A link that you schedule is saved in `~/.frostflow/schedule.json` as you typed it. Do not schedule links that hold a login.
