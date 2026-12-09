// Browser smoke for authenticated workspace and browse; it creates and revokes
// a session but does not create or change farm data.
const assert = require('node:assert/strict');
const { pathToFileURL } = require('node:url');
const path = require('node:path');

async function main() {
  const base = process.env.AGBOT_TEST_URL;
  const code = process.env.AGBOT_TEST_ACCESS_CODE;
  if ((process.env.AGBOT_TEST_DISPOSABLE !== '1' && process.env.AGBOT_TEST_READ_ONLY !== '1') || !base || !code) {
    throw new Error('Set AGBOT_TEST_READ_ONLY=1 (or AGBOT_TEST_DISPOSABLE=1), AGBOT_TEST_URL and AGBOT_TEST_ACCESS_CODE.');
  }
  const origin = new URL(base);
  assert.ok(['http:', 'https:'].includes(origin.protocol));
  assert.equal(origin.username + origin.password, '');
  const moduleName = process.env.PLAYWRIGHT_MODULE || 'playwright';
  const {chromium} = moduleName.endsWith('.mjs')
    ? await import(pathToFileURL(path.resolve(moduleName)).href) : require(moduleName);
  const args = process.env.AGBOT_TEST_SOFTWARE_WEBGL === '1'
    ? ['--use-angle=swiftshader', '--enable-unsafe-swiftshader'] : [];
  const browser = await chromium.launch({headless:true, args});
  let page, token, cookieSession;
  try {
    page = await browser.newPage();
    const errors = [], externalLeaks = [];
    page.on('pageerror', error => errors.push(error.message));
    page.on('request', request => {
      if (new URL(request.url()).origin !== origin.origin && request.headers().authorization) externalLeaks.push(request.url());
    });
    await page.goto(new URL('/portal/', origin).href);
    await page.locator('#access-code').fill(code);
    const loginPaths = ['/api/portal/login', '/api/portal/browser/login'].map(path => new URL(path, origin).href);
    const login = page.waitForResponse(r => loginPaths.includes(r.url()) && r.request().method() === 'POST');
    await page.locator('#login-submit').click();
    const loginResponse = await login;
    assert.equal(loginResponse.status(), 200, 'portal login');
    token = (await loginResponse.json()).token;
    cookieSession = new URL(loginResponse.url()).pathname === '/api/portal/browser/login';
    if (cookieSession) {
      const cookie = (await page.context().cookies(origin.href)).find(cookie => cookie.name === '__Host-atlas_session');
      assert.ok(cookie?.httpOnly && cookie.secure, 'secure browser session cookie');
      assert.equal(token, undefined, 'cookie login response contains no bearer token');
    } else {
      assert.ok(token, 'portal session');
    }
    async function assertSession(request) {
      if (cookieSession) {
        assert.match(await request.headerValue('cookie'), /__Host-atlas_session=/);
        assert.equal(await request.headerValue('authorization'), null);
      } else {
        assert.ok((await request.headerValue('authorization'))?.startsWith('Bearer '));
      }
    }
    await page.waitForURL('**/#/home');
    let next = page.waitForResponse(response => response.url().includes('/api/farms') && response.request().method() === 'GET', {timeout:20000});
    await page.goto(new URL('/workspace/', origin).href);
    let response = await next;
    assert.equal(response.status(), 200, 'workspace farms request');
    await assertSession(response.request());
    if (process.env.AGBOT_TEST_TILE_SCENE) {
      next = page.waitForResponse(r => r.url().includes('/products/ndvi/tiles/') && r.status() === 200, {timeout:20000});
      await page.evaluate(async scene => {
        const map = await import('/workspace/js/map.js');
        map.addProductLayer(scene, 'ndvi');
      }, process.env.AGBOT_TEST_TILE_SCENE);
      response = await next;
      await assertSession(response.request());
    }
    next = page.waitForResponse(response => response.url().includes('/api/stac/collections'), {timeout:30000});
    await page.goto(new URL('/browse', origin).href);
    response = await next;
    assert.equal(response.status(), 200, 'browse collections request');
    await assertSession(response.request());
    assert.deepEqual(externalLeaks, [], 'external requests must not receive the session');
    assert.deepEqual(errors, [], 'no uncaught browser exceptions');
    console.log(`Signed-in workspace and browse requests${process.env.AGBOT_TEST_TILE_SCENE ? ' and workspace tile' : ''} passed without leaking the session.`);
  } finally {
    try {
      if (page && (token || cookieSession)) {
        const result = await page.request.post(new URL('/api/portal/logout', origin).href, {
          headers: cookieSession ? {Origin: origin.origin} : {Authorization: `Bearer ${token}`},
          data: {}, maxRedirects: 0,
        });
        assert.ok(result.ok(), 'temporary portal session revoked');
      }
    } finally {
      await browser.close();
    }
  }
}
main().catch(error => { console.error(error.message); process.exitCode = 1; });
