// Story writer for the automatic queue. Runs on the Workers Free plan: Workers AI stops with an
// error when the daily free allocation is used up, so this can never create a charge.
// Callers authenticate with a GitHub Actions OIDC token from this repository, so no shared secret exists.
const MODEL = '@cf/google/gemma-4-26b-a4b-it';
const ISSUER = 'https://token.actions.githubusercontent.com';
const AUDIENCE = 'vdstudio-writer';
const REPOSITORY = 'watcharaponthod-code/vdstudio-actions';

const decode = part => Uint8Array.from(atob(part.replace(/-/g, '+').replace(/_/g, '/')), c => c.charCodeAt(0));
const parse = part => JSON.parse(new TextDecoder().decode(decode(part)));

export async function authorized(token, now = Date.now() / 1000, getKeys = fetchKeys) {
  const parts = (token || '').split('.');
  if (parts.length !== 3) return false;
  try {
    const header = parse(parts[0]);
    const claims = parse(parts[1]);
    if (header.alg !== 'RS256' || claims.iss !== ISSUER || claims.aud !== AUDIENCE
        || claims.repository !== REPOSITORY || !(claims.exp > now) || claims.nbf > now + 60) return false;
    const jwk = (await getKeys()).find(key => key.kid === header.kid);
    if (!jwk) return false;
    const key = await crypto.subtle.importKey('jwk', jwk, { name: 'RSASSA-PKCS1-v1_5', hash: 'SHA-256' }, false, ['verify']);
    return crypto.subtle.verify('RSASSA-PKCS1-v1_5', key, decode(parts[2]), new TextEncoder().encode(parts[0] + '.' + parts[1]));
  } catch {
    return false;
  }
}

async function fetchKeys() {
  const response = await fetch(ISSUER + '/.well-known/jwks', { cf: { cacheTtl: 3600 } });
  return (await response.json()).keys;
}

export default {
  async fetch(request, env) {
    if (request.method !== 'POST' || new URL(request.url).pathname !== '/ai') {
      return new Response('Unknown operation', { status: 404 });
    }
    const token = (request.headers.get('Authorization') || '').replace(/^Bearer /, '');
    if (!(await authorized(token))) {
      return new Response('Unauthorized', { status: 401 });
    }
    const body = await request.text();
    if (body.length > 1_500_000) return new Response('Input too large', { status: 413 });
    try {
      const { messages } = JSON.parse(body);
      const result = await env.AI.run(MODEL, {
        messages, max_completion_tokens: 1800, temperature: 0.4,
        chat_template_kwargs: { enable_thinking: false },
      });
      const text = result.choices?.[0]?.message?.content ?? result.response;
      if (typeof text !== 'string') throw new TypeError('Missing model output');
      return Response.json({ text, usage: result.usage });
    } catch (error) {
      const message = String(error);
      // Only Cloudflare's own daily-allocation error (code 4006) is a quota; anything else, such as a
      // retired model (5028), must not look like one.
      if (/4006|daily free allocation/i.test(message)) {
        return new Response('Workers AI free allocation used up: ' + message.slice(0, 200), { status: 429 });
      }
      return new Response('Workers AI request failed: ' + message.slice(0, 200), { status: 502 });
    }
  },
};
