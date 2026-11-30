import assert from 'node:assert/strict';
import test from 'node:test';
import { setImmediate } from 'node:timers/promises';
import { BridgeServer } from '../dist/server.js';
import { WhatsAppClient } from '../dist/whatsapp.js';

function client(onMessage = () => {}) {
  return new WhatsAppClient({ authDir: '', mediaRoots: [], onMessage });
}

test('group voice includes authenticated member keys and a downloaded audio path', async () => {
  const messages = [];
  const wa = client(msg => messages.push(msg));
  const key = {
    remoteJid: 'group@g.us', participant: '44@lid', participantAlt: '55@s.whatsapp.net', id: 'a',
  };
  const audioMessage = { mimetype: 'audio/ogg; codecs=opus', contextInfo: { mentionedJid: ['99@lid'] } };
  const voice = { key, message: { audioMessage }, messageTimestamp: 17 };
  wa.sock = { user: { lid: '99:2@lid' } };
  let downloads = 0;
  wa.downloadMedia = async (envelope, mime) => {
    assert.equal(envelope, voice);
    assert.equal(mime, audioMessage.mimetype);
    downloads++;
    return 'media/sample.ogg';
  };
  await wa.handleInbound(voice);
  assert.deepEqual(messages[0], {
    id: 'a', sender: key.remoteJid, pn: '', participant: key.participant,
    participantAlt: key.participantAlt, isGroup: true, wasMentioned: true,
    content: '[Voice Message]', media: ['media/sample.ogg'], timestamp: 17,
  });
  await wa.handleInbound({ ...voice, key: { remoteJid: key.remoteJid } });
  assert.equal(downloads, 1);
  assert.equal(messages.length, 1);
});

test('direct voice retains its contact and reports unavailable media to Python', async () => {
  const messages = [];
  const wa = client(msg => messages.push(msg));
  wa.downloadMedia = async () => null;
  await wa.handleInbound({
    key: { remoteJid: '44@lid', remoteJidAlt: '55@s.whatsapp.net', id: 'a' },
    message: { audioMessage: {} }, messageTimestamp: 27,
  });
  assert.deepEqual(messages[0], {
    id: 'a', sender: '44@lid', pn: '55@s.whatsapp.net', isGroup: false,
    content: '[Voice Message]', timestamp: 27,
  });
});

test('bridge authentication handles unequal lengths, multibyte tokens and invalid types', () => {
  const bridge = new BridgeServer(0, '', 'token-秘密', []);
  assert.equal(bridge.acceptsToken('token-秘密'), true);
  for (const token of ['token-秘密x', 'token-秘密'.slice(1), '', 'token-机密', {}, undefined]) {
    assert.equal(bridge.acceptsToken(token), false);
  }
});

test('reconnect failures schedule one retry and disconnect cancels pending or in-flight retries', async t => {
  const wa = client();
  const pending = new Set();
  t.mock.method(globalThis, 'setTimeout', callback => { pending.add(callback); return callback; });
  t.mock.method(globalThis, 'clearTimeout', callback => { pending.delete(callback); });
  t.mock.method(console, 'error', () => {});
  const tick = () => {
    assert.equal(pending.size, 1);
    const [callback] = pending;
    pending.delete(callback);
    callback();
  };
  wa.openSocket = async () => { throw new Error('offline'); };
  wa.scheduleReconnect(wa.generation);
  wa.scheduleReconnect(wa.generation);
  tick();
  await setImmediate();
  assert.equal(pending.size, 1);
  await wa.disconnect();
  assert.equal(pending.size, 0);

  let fail;
  wa.openSocket = () => new Promise((_, reject) => { fail = reject; });
  wa.scheduleReconnect(wa.generation);
  tick();
  await wa.disconnect();
  fail(new Error('stopped'));
  await setImmediate();
  assert.equal(pending.size, 0);
});
