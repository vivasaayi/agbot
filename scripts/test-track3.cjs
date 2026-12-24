// Disposable TLS ingress for real shared-auth, the Atlas bridge and Geo Hub.
// The only simulated identity provider is the external Google OAuth boundary.
const assert = require('node:assert/strict');
const { execFileSync, spawn } = require('node:child_process');
const { randomBytes, X509Certificate, createHash } = require('node:crypto');
const { readFileSync, writeFileSync, existsSync, mkdirSync, copyFileSync } = require('node:fs');
const http = require('node:http');
const https = require('node:https');
const path = require('node:path');
const { setTimeout: delay } = require('node:timers/promises');
const shared = path.resolve(process.env.SHARED_AUTH_ROOT || '../shared-auth');
const { chromium } = require(
  process.env.PLAYWRIGHT_MODULE || path.join(shared, 'node_modules/playwright'),
);
const work = process.argv[2];
const gateway = work + '/auth.sock';
const bridge = work + '/bridge.sock';
const googleCookie = '__Host-agbot-google-staging';
const email = 'owner@example.test';
const cleanup = [];

async function listen(server) {
  await new Promise((ok, fail) => server.on('error', fail).listen(0, '127.0.0.1', ok));
  cleanup.push(() => server.close());
  return server.address().port;
}

async function start(bin, args, env, ready) {
  const child = spawn(bin, args, {
    cwd: work,
    env: { PATH: process.env.PATH, ...env },
    stdio: 'ignore',
  });
  child.on('error', () => {});
  cleanup.push(() => child.kill());
  for (let i = 0; i < 150; i++) {
    if (!child.pid || child.exitCode !== null) break;
    if (await ready()) return;
    await delay(100);
  }
  throw new Error(path.basename(bin) + ' did not start');
}

function forward(req, res, destination, headers) {
  const upstream = http.request({ ...destination, method: req.method, headers }, (reply) => {
    res.writeHead(reply.statusCode, reply.headers);
    reply.pipe(res);
  });
  upstream.on('error', () => res.writeHead(502).end());
  req.pipe(upstream);
}

async function main() {
  const google_port = await listen(
    http.createServer((req, res) => {
      if (req.url !== '/oauth2/auth') return res.writeHead(404).end();
      const cookie = req.headers.cookie || '';
      if (!cookie.includes(googleCookie + '=')) return res.writeHead(401).end();
      const owner = cookie.includes(googleCookie + '=owner');
      res.writeHead(202, { 'X-Auth-Request-Email': owner ? email : 'foreign@example.test' }).end();
    }),
  );
  const reserve = http.createServer();
  const hub_port = await listen(reserve);
  await new Promise((ok) => reserve.close(ok));
  const code = randomBytes(32).toString('hex');
  const hub = 'http://127.0.0.1:' + hub_port;
  await start(
    path.resolve(process.env.AGBOT_HUB_BINARY || 'target/debug/geo_hub'),
    [],
    {
      RUNTIME_MODE: 'SIMULATION',
      GEO_HUB__RUNTIME_MODE: 'simulation',
      GEO_HUB__DATABASE_URL: 'sqlite://' + work + '/fixture.db?mode=rwc',
      GEO_HUB__BIND_ADDRESS: '127.0.0.1:' + hub_port,
      GEO_HUB__DATA_ROOT: work + '/data',
      GEO_HUB__WORKSPACE_WEB_ROOT: path.resolve('geo_hub/web'),
      GEO_HUB__PIPELINE__ENABLED: 'false',
      GEO_HUB__BOOTSTRAP__ACCESS_CODE: code,
      GEO_HUB__BOOTSTRAP__SEED_DEMO: 'true',
      GEO_HUB__SECURITY__REQUIRE_SESSION: 'true',
      GEO_HUB__SECURITY__RATE_LIMIT_PER_MIN: '0',
    },
    () =>
      fetch(hub + '/health').then(
        (r) => r.ok,
        () => false,
      ),
  );
  assert.equal((await fetch(hub + '/api/portal/fields')).status, 401);

  let observedAuthorization;
  const tls = https.createServer(
    { key: readFileSync(work + '/tls.key'), cert: readFileSync(work + '/tls.crt') },
    (req, res) => {
      const headers = { host: req.headers.host, cookie: req.headers.cookie || '' };
      if (req.headers.origin) headers.origin = req.headers.origin;
      if (req.headers['content-type']) headers['content-type'] = req.headers['content-type'];
      if (req.url.startsWith('/_passkey/'))
        return forward(req, res, { socketPath: gateway, path: req.url }, headers);
      if (req.url === '/api/portal/browser/config')
        return res
          .writeHead(200, { 'Content-Type': 'application/json' })
          .end(JSON.stringify({ gateway: true, google: false, cookie_login: true }));
      if (req.url === '/_identity/signed-out')
        return res.writeHead(200, { 'Content-Type': 'text/html' }).end('<h1>Signed out</h1>');
      if (req.url === '/api/portal/logout')
        return forward(req, res, { socketPath: bridge, path: '/logout' }, headers);
      const atlas = { hostname: '127.0.0.1', port: hub_port, path: req.url };
      if (!req.url.startsWith('/api/')) return forward(req, res, atlas, {});
      http
        .get(
          {
            socketPath: bridge,
            path: '/verify',
            headers: { ...headers, 'X-Original-Method': req.method },
          },
          (reply) => {
            reply.resume();
            if (reply.statusCode !== 204) return res.writeHead(reply.statusCode).end();
            const authorization = reply.headers['x-atlas-authorization'];
            if (!authorization) return res.writeHead(502).end();
            if (req.url === '/api/portal/fields') observedAuthorization = authorization;
            forward(req, res, atlas, { authorization });
          },
        )
        .on('error', () => res.writeHead(502).end());
    },
  );
  const origin = 'https://atlas.test:' + (await listen(tls));
  const audience = 'agbot-staging';
  const env = {
    AUTH_ORIGIN: origin,
    AUTH_AUDIENCE: audience,
    AUTH_DATABASE_FILE: work + '/db',
    AUTH_SIGNING_FILE: work + '/signing.pem',
  };
  const bin = path.join(shared, 'target/debug/shared-auth');
  const run = (...args) => execFileSync(bin, args, { env, encoding: 'utf8', stdio: 'pipe' }).trim();
  run('init');
  const [subject, invite] = run('invite', 'owner', 'admin').split(' ');
  await start(bin, ['serve-unix', gateway], { ...env, AUTH_OWNER: subject }, () => existsSync(gateway));
  async function startBridge(root, socket, org_id) {
    writeFileSync(
      root + '/bindings.json',
      JSON.stringify({
        origin,
        audience,
        gateway,
        google_port,
        hub_port,
        accounts: { [subject]: { email, role: 'admin', account_id: 'acct-local', org_id, code } },
      }),
      { mode: 0o600 },
    );
    await start(
      process.env.PYTHON || 'python3',
      ['-B', path.resolve('deploy/auth/bridge.py'), root, socket],
      {},
      () => existsSync(socket),
    );
  }
  await startBridge(work, bridge, 'org-local');
  const foreign = work + '/foreign';
  mkdirSync(foreign, { mode: 0o700 });
  copyFileSync(work + '/issuer.pem', foreign + '/issuer.pem');
  await startBridge(foreign, foreign + '/socket', 'org-foreign');
  // Trust just the ephemeral fixture key, including for service-worker scripts.
  const cert = new X509Certificate(readFileSync(work + '/tls.crt'));
  const pin = createHash('sha256')
    .update(cert.publicKey.export({ type: 'spki', format: 'der' }))
    .digest('base64');
  const browser = await chromium.launch({
    executablePath: process.env.CHROMIUM,
    args: [
      '--no-proxy-server',
      '--host-resolver-rules=MAP atlas.test 127.0.0.1',
      '--ignore-certificate-errors-spki-list=' + pin,
    ],
  });
  cleanup.push(() => browser.close());
  const mobile = process.env.ATLAS_MOBILE === '1';
  const context = await browser.newContext({
    viewport: mobile ? { width: 390, height: 844 } : { width: 1280, height: 850 },
    hasTouch: mobile,
    isMobile: mobile,
  });
  const page = await context.newPage();
  page.setDefaultTimeout(10000);
  const cdp = await context.newCDPSession(page);
  await cdp.send('WebAuthn.enable');
  await cdp.send('WebAuthn.addVirtualAuthenticator', {
    options: {
      protocol: 'ctap2',
      transport: 'usb',
      hasResidentKey: true,
      hasUserVerification: true,
      isUserVerified: true,
      automaticPresenceSimulation: true,
    },
  });
  const google = (value) =>
    context.addCookies([{ url: origin, name: googleCookie, value, secure: true, httpOnly: true }]);
  await google('owner');
  await page.goto(origin + '/_passkey/');
  await page.fill('#name', 'owner');
  await page.click('summary');
  await page.fill('#invite', invite);
  async function ceremony(action) {
    const done = page.waitForResponse((r) => r.url().endsWith('/_passkey/finish'));
    await page.click('#' + action);
    assert.equal((await done).status(), 200);
  }
  await ceremony('register');
  await page.waitForFunction(() => document.querySelector('#recovery').textContent.length === 64);
  console.log('PASS shared-auth invite and WebAuthn enrollment');
  const fields = () => page.evaluate(async () => (await fetch('/api/portal/fields')).status);
  assert.equal(await fields(), 401);
  await ceremony('login');
  await page.waitForURL(origin + '/');
  const cookies = await context.cookies(origin);
  const session = cookies.find((c) => c.name === '__Host-site-session');
  assert(session && session.secure && session.httpOnly && session.sameSite === 'Strict');
  await context.clearCookies({ name: googleCookie });
  assert.equal(await fields(), 401);
  await google('foreign');
  assert.equal(await fields(), 403);
  await google('owner');
  const cookie = cookies.map((c) => c.name + '=' + c.value).join('; ');
  const mismatch = await new Promise((ok, fail) => {
    http
      .get(
        {
          socketPath: foreign + '/socket',
          path: '/verify',
          headers: { Cookie: cookie, 'X-Original-Method': 'GET' },
        },
        (reply) => {
          reply.resume();
          ok(reply);
        },
      )
      .on('error', fail);
  });
  assert.equal(mismatch.statusCode, 403);
  assert(!mismatch.headers['x-atlas-authorization']);
  console.log('PASS valid passkey and Google identity denied for mismatched Hub organization');
  assert.equal(await fields(), 200);
  const checkHub = async () =>
    (await fetch(hub + '/api/portal/me', { headers: { authorization: observedAuthorization } })).status;
  assert.equal(await checkHub(), 200);
  await page.evaluate(() => localStorage.setItem('agbot_portal_token', 'expired'));
  await page.goto(origin + '/portal/');
  await page.locator('a.field-card').filter({ hasText: 'Sample California Field' }).waitFor();
  assert.equal(await page.evaluate(() => localStorage.getItem('agbot_portal_token') === null), true);
  console.log(
    'PASS Google boundary mismatch rejected, signed subject mapped to seeded field without browser bearer',
  );
  await page.waitForFunction(() => navigator.serviceWorker.controller !== null);
  const denied = await new Promise((resolve, reject) => {
    https.request(origin + '/api/portal/logout', {
      method: 'POST',
      ca: cert.toString(),
      family: 4,
      lookup: (_, options, done) => done(null, '127.0.0.1', 4),
      headers: { Origin: 'https://unrelated.test', Cookie: cookie },
    }, response => {
      response.resume();
      resolve(response.statusCode);
    }).on('error', reject).end();
  });
  assert.equal(denied, 403);
  assert.equal(await fields(), 200);
  console.log('PASS active service worker and cross-origin logout denial', mobile ? 'mobile' : 'desktop');
  const logout = page.waitForResponse((r) => r.url().endsWith('/api/portal/logout'));
  await page.click('#logout-button');
  assert.equal((await logout).status(), 200);
  await page.waitForURL(origin + '/_identity/signed-out');
  assert.equal(await checkHub(), 401);
  assert(!(await context.cookies(origin)).some((c) => [session.name, googleCookie].includes(c.name)));
  await context.addCookies(cookies);
  assert.equal(await fields(), 401);
  console.log('PASS signed-out page, Hub token revocation, cookie clearing and server replay rejection');
  await page.goto(origin + '/_passkey/');
  await page.fill('#name', 'owner');
  await ceremony('login');
  await page.waitForURL(origin + '/');
  assert.equal(await fields(), 200);
  run('disable', 'owner');
  assert.equal(await fields(), 401);
  console.log('PASS account disable blocks an already signed-in client');
}

main()
  .catch((err) => {
    console.error(err.message.split('\n')[0]);
    process.exitCode = 1;
  })
  .finally(async () => {
    for (const stop of cleanup.reverse()) await stop();
  });
