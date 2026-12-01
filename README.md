# Engage

Engage is an open-source ([AGPL-3.0](LICENSE)), self-hosted campus engagement platform designed for modern higher education institutions and learning communities. It unifies student organizations, clubs, audited memberships, event programming, capacity-locked RSVPs, and check-in attendance tracking.

Engage bridges traditional residential campus life and online learning ecosystems through **LTI 1.3**, **OAuth 2.0**, **OpenID Connect (OIDC)**, and **SAML 2.0** integration with Learning Management Systems and campus identity providers (**Open edX**, **Moodle**, and **Canvas**). Every LTI launch cryptographically binds to the user's LMS or SSO account, providing frictionless single sign-on while preserving top-level web security and mobile responsiveness.

Engage is a single-institution, API-first architecture featuring a high-performance **React 19 + TypeScript + Tailwind CSS** single-page application served over an authenticated **Python 3.11 / Django 5.2 REST Framework** backend.

---

## Installation & Deployment Options

Engage has three deployment paths:

1. [Open edX via Tutor (`tutor-contrib-engage`)](docs/install/open-edx-tutor.md) (Recommended for Open edX sites)
2. [Docker Compose](docs/install/docker-compose.md) (Recommended for standalone containers and reverse-proxy deployments)
3. [Standalone Python / Virtualenv](docs/install/standalone.md) (For bare-metal and traditional VM environments)

---

## License

Engage is open-source software licensed under the **GNU Affero General Public License v3.0 (AGPL-3.0)**. See [LICENSE](LICENSE) for the full license text.

The Moodle companion plugin in `moodle-plugin/local_engage/` is a separate program licensed under the **GNU General Public License v3.0 or later** (see its own `LICENSE`), because Moodle requires GPL for plugins that implement its interfaces. It communicates with Engage only over HTTP and LTI and shares no code with the service.
