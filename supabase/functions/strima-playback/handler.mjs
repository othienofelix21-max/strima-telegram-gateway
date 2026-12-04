import { signPlaybackUrl } from './signing.mjs';

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const CORS = {
  'access-control-allow-origin': '*',
  'access-control-allow-headers': 'authorization, apikey, content-type, x-client-info',
  'access-control-allow-methods': 'POST, OPTIONS',
  'cache-control': 'no-store',
  'content-type': 'application/json; charset=utf-8',
};

function reply(status, message) {
  return new Response(JSON.stringify(message), { status, headers: CORS });
}

async function readSmallJson(request) {
  const declared = Number(request.headers.get('content-length') || 0);
  if (declared > 2048 || !request.body) throw new Error('Invalid request');
  const reader = request.body.getReader();
  const decoder = new TextDecoder('utf-8', { fatal: true });
  let size = 0;
  let text = '';
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > 2048) {
      await reader.cancel();
      throw new Error('Invalid request');
    }
    text += decoder.decode(value, { stream: true });
  }
  return JSON.parse(text + decoder.decode());
}

// The client supplies a catalogue ID, never a URL or a user ID. The user's
// bearer token is sent to Supabase for every authorization and data lookup.
export function createPlaybackHandler(env, fetcher = fetch, now = () => Date.now()) {
  return async function playbackHandler(request) {
    if (request.method === 'OPTIONS') return new Response(null, { status: 204, headers: CORS });
    if (request.method !== 'POST') return reply(405, { error: 'Method not allowed.' });

    const auth = request.headers.get('authorization') || '';
    if (!/^Bearer\s+\S+$/i.test(auth)) return reply(401, { error: 'Sign in to continue.' });

    const base = (env.SUPABASE_URL || '').replace(/\/$/, '');
    const apiKey = env.SUPABASE_ANON_KEY || '';
    const secret = env.STRIMA_BUNNY_SIGNING_KEY || '';
    const allowedHost = (env.STRIMA_BUNNY_HOST || '').toLowerCase();
    if (!base || !apiKey || !secret || !allowedHost) {
      return reply(503, { error: 'Playback is not configured.' });
    }

    let payload;
    try {
      payload = await readSmallJson(request);
    } catch (_) {
      return reply(400, { error: 'Invalid request.' });
    }
    if (!payload || !['movie', 'episode'].includes(payload.type) ||
        typeof payload.id !== 'string' || !UUID.test(payload.id)) {
      return reply(400, { error: 'Invalid content selection.' });
    }

    const headers = { apikey: apiKey, authorization: auth, 'content-type': 'application/json' };
    async function getJson(path, init = {}) {
      const response = await fetcher(base + path, {
        ...init, headers, signal: AbortSignal.timeout(10000),
      });
      if (!response.ok) {
        const error = new Error('Upstream request failed');
        error.status = response.status;
        throw error;
      }
      return response.json();
    }

    try {
      let identity;
      try {
        identity = await getJson('/auth/v1/user');
      } catch (error) {
        if (error.status === 401 || error.status === 403) {
          return reply(401, { error: 'Sign in to continue.' });
        }
        throw error;
      }
      if (!identity || !UUID.test(identity.id || '')) return reply(401, { error: 'Sign in to continue.' });
      const profileQuery = new URLSearchParams({
        id: 'eq.' + identity.id, select: 'is_blocked', limit: '1',
      });
      const profiles = await getJson(`/rest/v1/profiles?${profileQuery}`);
      if (!Array.isArray(profiles) || profiles.length !== 1 || profiles[0].is_blocked !== false) {
        return reply(403, { error: 'This account cannot access videos.' });
      }
      const kind = payload.type;
      const argName = kind === 'movie' ? 'p_movie_id' : 'p_episode_id';
      const allowed = await getJson(`/rest/v1/rpc/can_watch_${kind}`, {
        method: 'POST', body: JSON.stringify({ [argName]: payload.id }),
      });
      if (allowed !== true) return reply(403, { error: 'A subscription is required.' });

      const table = kind === 'movie' ? 'movies' : 'episodes';
      const params = new URLSearchParams({
        id: 'eq.' + payload.id, select: 'playback_url,is_free,duration_minutes,status', limit: '1',
      });
      const rows = await getJson(`/rest/v1/${table}?${params}`);
      const item = Array.isArray(rows) ? rows[0] : null;
      if (!item || item.status !== 'published' || typeof item.playback_url !== 'string') {
        return reply(404, { error: 'Video unavailable.' });
      }

      const current = Math.floor(now() / 1000);
      const duration = Number(item.duration_minutes);
      // A progressive MP4 player may make later range requests. The app must
      // request a fresh URL and resume playback after a token expires.
      const ttl = Number.isFinite(duration) && duration > 0
        ? Math.min(21600, Math.max(7200, Math.ceil(duration * 60 + 5400)))
        : 21600;
      let expires = current + ttl;
      if (item.is_free !== true) {
        const staff = await getJson('/rest/v1/rpc/is_staff', { method: 'POST', body: '{}' });
        if (staff !== true) {
          const subscriptions = await getJson('/rest/v1/rpc/get_my_subscription_details', {
            method: 'POST', body: '{}',
          });
          const subscription = Array.isArray(subscriptions) ? subscriptions[0] : null;
          const end = Date.parse(subscription?.expires_at || '');
          if (!subscription?.has_active_subscription || !Number.isFinite(end)) {
            return reply(403, { error: 'A subscription is required.' });
          }
          expires = Math.min(expires, Math.floor(end / 1000));
        }
      }
      if (expires <= current + 5) return reply(403, { error: 'A subscription is required.' });
      const url = await signPlaybackUrl(item.playback_url, allowedHost, secret, expires);
      return reply(200, { url, expires_at: new Date(expires * 1000).toISOString() });
    } catch (_) {
      return reply(503, { error: 'Could not authorize this video. Please try again.' });
    }
  };
}
