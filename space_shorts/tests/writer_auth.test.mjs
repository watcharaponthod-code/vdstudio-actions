import test from 'node:test';
import assert from 'node:assert/strict';
import { authorized } from '../writer/index.mjs';

const pair = await crypto.subtle.generateKey(
  { name: 'RSASSA-PKCS1-v1_5', modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: 'SHA-256' },
  true, ['sign', 'verify']);
const keys = async () => [{ ...(await crypto.subtle.exportKey('jwk', pair.publicKey)), kid: 'k' }];
const b64 = value => Buffer.from(value).toString('base64url');

async function token(changes = {}) {
  const head = b64(JSON.stringify({ alg: 'RS256', kid: 'k' }));
  const body = b64(JSON.stringify({
    iss: 'https://token.actions.githubusercontent.com', aud: 'vdstudio-writer',
    repository: 'watcharaponthod-code/vdstudio-actions', exp: 2000, nbf: 0, ...changes,
  }));
  const signature = await crypto.subtle.sign('RSASSA-PKCS1-v1_5', pair.privateKey, Buffer.from(head + '.' + body));
  return head + '.' + body + '.' + b64(signature);
}

test('only a current token from this repository is accepted', async () => {
  assert.equal(await authorized(await token(), 1000, keys), true);
  assert.equal(await authorized(await token({ repository: 'someone/else' }), 1000, keys), false);
  assert.equal(await authorized(await token({ aud: 'other' }), 1000, keys), false);
  assert.equal(await authorized(await token(), 3000, keys), false);
  const valid = await token();
  assert.equal(await authorized(valid.slice(0, -4) + 'AAAA', 1000, keys), false);
  assert.equal(await authorized('', 1000, keys), false);
});
