import assert from 'node:assert/strict';
import test from 'node:test';
import { shouldProcessMessageUpsert } from '../app/services/whatsapp_message_filter.mjs';

const bridgeStartedAt = 1_000;

test('processes new notify messages', () => {
  assert.equal(shouldProcessMessageUpsert({
    type: 'notify',
    message: {},
    isConnectedAccount: false,
    bridgeStartedAt,
  }), true);
});

test('processes recent self-chat append messages only', () => {
  const common = {
    type: 'append',
    message: { key: { fromMe: true }, messageTimestamp: 950 },
    isConnectedAccount: true,
    bridgeStartedAt,
  };
  assert.equal(shouldProcessMessageUpsert(common), true);
  assert.equal(shouldProcessMessageUpsert({
    ...common,
    isConnectedAccount: false,
  }), false);
  assert.equal(shouldProcessMessageUpsert({
    ...common,
    message: { key: { fromMe: false }, messageTimestamp: 950 },
  }), false);
  assert.equal(shouldProcessMessageUpsert({
    ...common,
    message: { key: { fromMe: true }, messageTimestamp: 879 },
  }), false);
});
