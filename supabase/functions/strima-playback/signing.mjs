const encoder = new TextEncoder();

// Bunny CDN's query-string HS256 token for an exact path without extra parameters.
export async function signPlaybackUrl(rawUrl, allowedHost, secret, expires) {
  const url = new URL(rawUrl);
  if (!allowedHost || !secret || !Number.isSafeInteger(expires) || expires <= 0 ||
      url.protocol !== 'https:' || url.hostname !== allowedHost || url.port ||
      url.username || url.password || url.search || url.hash ||
      !/^\/movie\/[1-9][0-9]*$/.test(url.pathname)) {
    throw new Error('Unsupported playback URL');
  }

  const key = await crypto.subtle.importKey(
    'raw', encoder.encode(secret), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign'],
  );
  const mac = await crypto.subtle.sign('HMAC', key, encoder.encode(url.pathname + expires));
  const bytes = new Uint8Array(mac);
  let binary = '';
  for (const byte of bytes) binary += String.fromCharCode(byte);
  const token = 'HS256-' + btoa(binary).replaceAll('+', '-').replaceAll('/', '_').replace(/=+$/, '');
  url.searchParams.set('token', token);
  url.searchParams.set('expires', String(expires));
  return url.toString();
}
