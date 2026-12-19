import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
const root = new URL('../../web/portal/js/', import.meta.url);
const dataModule = text => 'data:text/javascript;base64,' + Buffer.from(text).toString('base64');
const auth = dataModule(await readFile(new URL('auth.js', root), 'utf8'));
const api = await import(dataModule((await readFile(new URL('api.js', root), 'utf8')).replace('"./auth.js"', JSON.stringify(auth))
  .replace('"/workspace/gis/client.mjs"', JSON.stringify(new URL('../../web/gis/client.mjs', import.meta.url).href))));
test('protected tile, report, and availability requests carry the session', async () => {
  globalThis.window = {localStorage: {getItem: () => 'session'}, location:{hash:'#/field/test'}};
  const requests=[];
  globalThis.fetch = async (url, options) => { requests.push({url,options}); return new Response('bytes',{status:200}); };
  assert.equal((await api.catalogTileBlob('product:one',{z:12,x:1,y:2})).size,5);
  assert.equal((await api.downloadReport('report:one')).size,5);
  assert.equal(await api.sceneProductAvailable('scene','ndvi'), true);
  assert.match(requests[0].url,/product%3Aone\/tiles\/12\/1\/2.png$/);
  for (const {options} of requests) assert.equal(options.headers.Authorization,'Bearer session');
});
test('binary downloads clear expired sessions and navigate to login', async () => {
  let cleared=0;
  globalThis.window={localStorage:{getItem:()=> 'expired',removeItem:()=>cleared++},location:{hash:'#/reports'}};
  globalThis.fetch=async()=>new Response('',{status:401});
  await assert.rejects(()=>api.downloadReport('report'), /session|unauthorized/i);
  assert.equal(window.location.hash,'#/login');
  assert.equal(cleared,2);
});

test("SDK observation request carries the session, cancellation and exact point", async (t) => {
  const controller = new AbortController();
  const sample = { status: "valid", value: 0 };
  const field = "field A";
  const point = [-93.685, 41.1];
  const previous = globalThis.window;
  globalThis.window = {localStorage: {getItem: () => "session"}};
  t.after(() => {globalThis.window = previous;});
  t.mock.method(globalThis, "fetch", async (url, options) => {
    assert.match(url, /^\/api\/portal\/fields\/field%20A\/observations\?/);
    const args = new URL(url, "https://local.test").searchParams;
    assert.equal(args.get("kind"), "ndvi");
    assert.equal(args.get("longitude"), "-93.685");
    assert.equal(args.get("latitude"), "41.1");
    assert.equal(options.headers.Authorization, "Bearer session");
    assert.equal(options.signal, controller.signal);
    return Response.json({field_id: field, kind: "ndvi", point, observations: [sample]});
  });
  const page = await api.pixelHistory(field, point, controller.signal);
  assert.deepEqual(page.observations, [sample]);
});

test("an aborted pixel lookup cannot clear the active session", async (t) => {
  const controller = new AbortController();
  const previous = globalThis.window;
  let cleared = false;
  globalThis.window = {
    localStorage: {getItem: () => "session", removeItem: () => { cleared = true; }},
    location: {hash: "#/field/test"},
  };
  t.after(() => {globalThis.window = previous;});
  t.mock.method(globalThis, "fetch", async () => {
    controller.abort();
    return new Response("", {status: 401});
  });
  await assert.rejects(api.pixelHistory("field", [0,0], controller.signal), {name: "AbortError"});
  assert.equal(cleared, false);
  assert.equal(window.location.hash, "#/field/test");
});
