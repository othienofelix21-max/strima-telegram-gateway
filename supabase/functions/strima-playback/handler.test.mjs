import test from 'node:test';
import assert from 'node:assert/strict';
import { createHmac } from 'node:crypto';
import { createPlaybackHandler } from './handler.mjs';
import { signPlaybackUrl } from './signing.mjs';

const id = 'b0151554-1122-4333-8444-555555555555';
const env = {
  SUPABASE_URL: 'https://project.example',
  SUPABASE_ANON_KEY: 'test-public-key',
  STRIMA_BUNNY_SIGNING_KEY: 'test-secret',
  STRIMA_BUNNY_HOST: 'cdn.example',
};
const now = () => 1_700_000_000_000;
const headers = { authorization: 'Bearer user-session', 'content-type': 'application/json' };
const body = JSON.stringify({ type: 'episode', id });
const request = (auth = headers, data = body) => new Request('https://function.example', {
  method: 'POST', headers: auth, body: data,
});
const json = value => new Response(JSON.stringify(value), { status: 200 });

function fakeSupabase({ allowed = true, blocked = false, free = false, staff = false, expires = '2023-11-14T23:13:20Z', url = 'https://cdn.example/movie/42' } = {}) {
  const calls = [];
  const fetcher = async (urlString, options) => {
    const url = new URL(urlString);
    calls.push(url.pathname);
    assert.equal(options.headers.authorization, 'Bearer user-session');
    if (url.pathname === '/auth/v1/user') return json({ id });
    if (url.pathname === '/rest/v1/profiles') return json([{ is_blocked: blocked }]);
    if (url.pathname === '/rest/v1/rpc/can_watch_episode') return json(allowed);
    if (url.pathname === '/rest/v1/episodes') return json([{ playback_url: urlValue, is_free: free, duration_minutes: 60, status: 'published' }]);
    if (url.pathname === '/rest/v1/rpc/is_staff') return json(staff);
    if (url.pathname === '/rest/v1/rpc/get_my_subscription_details') return json([{ has_active_subscription: true, expires_at: expires }]);
    throw new Error('Unexpected request');
  };
  const urlValue = url;
  return { calls, fetcher };
}

test('Bunny signature matches an independent HMAC calculation', async () => {
  const expires = 1_700_010_000;
  const url = new URL(await signPlaybackUrl('https://cdn.example/movie/42', 'cdn.example', 'test-secret', expires));
  const expected = createHmac('sha256', 'test-secret').update('/movie/42' + expires).digest('base64url');
  assert.equal(url.searchParams.get('token'), 'HS256-' + expected);
  assert.equal(url.searchParams.get('expires'), String(expires));
});

test('untrusted media destinations and query strings cannot be signed', async () => {
  for (const url of ['http://cdn.example/movie/42', 'https://evil.example/movie/42',
    'https://cdn.example/movie/42?redirect=x', 'https://cdn.example/admin',
    'https://user@cdn.example/movie/42', 'https://cdn.example/movie/0']) {
    await assert.rejects(signPlaybackUrl(url, 'cdn.example', 'test-secret', 100));
  }
});

test('missing authentication is refused before contacting Supabase', async () => {
  const fake = fakeSupabase();
  const result = await createPlaybackHandler(env, fake.fetcher, now)(request({ 'content-type': 'application/json' }));
  assert.equal(result.status, 401);
  assert.deepEqual(fake.calls, []);
});

test('an invalid session is refused', async () => {
  const fetcher = async () => new Response('invalid session', { status: 401 });
  const result = await createPlaybackHandler(env, fetcher, now)(request());
  assert.equal(result.status, 401);
});

test('an oversized request is rejected', async () => {
  const fake = fakeSupabase();
  const result = await createPlaybackHandler(env, fake.fetcher, now)(request(headers, JSON.stringify({ type: 'episode', id, padding: 'x'.repeat(2048) })));
  assert.equal(result.status, 400);
  assert.deepEqual(fake.calls, []);
});

test('a denied episode never returns or signs a video URL', async () => {
  const fake = fakeSupabase({ allowed: false });
  const result = await createPlaybackHandler(env, fake.fetcher, now)(request());
  assert.equal(result.status, 403);
  assert.deepEqual(fake.calls, ['/auth/v1/user', '/rest/v1/profiles', '/rest/v1/rpc/can_watch_episode']);
  assert.ok(!JSON.stringify(await result.json()).includes('cdn.example'));
});

test('a blocked account cannot obtain a video URL even with a valid session', async () => {
  const fake = fakeSupabase({ blocked: true });
  const result = await createPlaybackHandler(env, fake.fetcher, now)(request());
  assert.equal(result.status, 403);
  assert.deepEqual(fake.calls, ['/auth/v1/user', '/rest/v1/profiles']);
});

test('a paid user receives a signed URL capped to subscription expiry', async () => {
  const fake = fakeSupabase();
  const result = await createPlaybackHandler(env, fake.fetcher, now)(request());
  assert.equal(result.status, 200);
  assert.equal(result.headers.get('cache-control'), 'no-store');
  const data = await result.json();
  const parsed = new URL(data.url);
  assert.equal(parsed.pathname, '/movie/42');
  assert.equal(Number(parsed.searchParams.get('expires')), Date.parse('2023-11-14T23:13:20Z') / 1000);
  assert.ok(parsed.searchParams.get('token').startsWith('HS256-'));
  assert.ok(!JSON.stringify(data).includes(env.STRIMA_BUNNY_SIGNING_KEY));
});

test('a free item does not require a subscription lookup', async () => {
  const fake = fakeSupabase({ free: true });
  const result = await createPlaybackHandler(env, fake.fetcher, now)(request());
  assert.equal(result.status, 200);
  assert.ok(!fake.calls.includes('/rest/v1/rpc/get_my_subscription_details'));
});

test('unsupported video hosts fail closed without exposing the source', async () => {
  const fake = fakeSupabase({ free: true, url: 'https://elsewhere.example/movie/42' });
  const result = await createPlaybackHandler(env, fake.fetcher, now)(request());
  assert.equal(result.status, 503);
  assert.ok(!JSON.stringify(await result.json()).includes('elsewhere.example'));
});

test('missing signing configuration fails closed', async () => {
  const fake = fakeSupabase();
  const result = await createPlaybackHandler({ ...env, STRIMA_BUNNY_SIGNING_KEY: '' }, fake.fetcher, now)(request());
  assert.equal(result.status, 503);
  assert.deepEqual(fake.calls, []);
});
