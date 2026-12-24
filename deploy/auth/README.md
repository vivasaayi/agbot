# Atlas gateway adapter

This staging adapter uses a private Nginx auth_request socket. Each protected
request checks the Google proxy on loopback and the per-site shared-auth
gateway over a Unix socket. It checks the signed subject, issuer, audience,
role, user verification, lifetime and exact approved email. A matching
account and organization from Geo Hub are required before forwarding an
internal authorization header. The gateway role grants no additional farm
permissions. The public explorer remains separate.

The adapter uses the existing private access-code exchange. The application
continues to authorize every resource. Hub bearer credentials stay in the
adapter process and the loopback request. Browser state consists of the
Google and passkey cookies. Logout revokes the gateway and internal session
and expires both cookies. Idle cleanup and graceful shutdown attempt Hub
revocation. An abrupt process loss can leave an unreachable internal session
until the Hub expires it. Never expose the Hub or the adapter directly.

Deployment and live acceptance instructions live in the sibling infra
checkout under vps/ansible/apps/agbot/README.md. The initial policy binds one
approved owner. Each private service has a separate staging identity. The
application image can stay on the previous release during activation because
the bridge playbook installs app.js and sw.js from the verified revision,
and the authenticated Nginx configuration serves those two assets.
Update the adapter assets alongside future portal releases.

## Local acceptance

Use Python 3.12 with PyJWT and cryptography, Node, Docker and OpenSSL.
Build the SQLite Geo Hub binary with cargo build --locked -p geo_hub --bin geo_hub.
The sibling shared-auth checkout needs its normal debug build, Playwright
dependencies and Chromium. Run from the AGBot root.

```sh
python3 -B deploy/auth/test_bridge.py
bash scripts/test ui
PYTHON=python3 bash scripts/test-track3.sh
ATLAS_MOBILE=1 PYTHON=python3 bash scripts/test-track3.sh
```

The browser harness uses a temporary PostgreSQL database, a fresh TLS
origin, a virtual WebAuthn authenticator, a simulated Google proxy and the
real gateway, adapter and Geo Hub. It never enrolls a staging credential.
