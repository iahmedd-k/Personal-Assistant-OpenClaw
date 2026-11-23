import { pathToFileURL } from 'node:url';
import path from 'node:path';
import fs from 'node:fs';
import http from 'node:http';
import { execFileSync } from 'node:child_process';
import { createRequire } from 'node:module';
import { shouldProcessMessageUpsert } from './whatsapp_message_filter.mjs';

const require = createRequire(import.meta.url);

// Locate Baileys and Pino dynamically from OpenClaw's portable node repository
const localAppData = process.env.LOCALAPPDATA || path.join(process.env.USERPROFILE || '', 'AppData', 'Local');
const portableNodeModules = path.join(localAppData, 'OpenClaw', 'deps', 'portable-node', 'node_modules', '@openclaw', 'whatsapp', 'node_modules');
let baileysPath = process.env.BAILEYS_MODULE_PATH || path.join(portableNodeModules, 'baileys', 'lib', 'index.js');
let pinoPath = process.env.PINO_MODULE_PATH || path.join(portableNodeModules, 'baileys', 'node_modules', 'pino');

if (!fs.existsSync(baileysPath)) {
  try {
    baileysPath = require.resolve('@whiskeysockets/baileys');
  } catch (scopedPackageError) {
    try {
      baileysPath = require.resolve('baileys');
    } catch (legacyPackageError) {
      // The configured OpenClaw module path remains the fallback.
    }
  }
}
if (!fs.existsSync(pinoPath)) {
  try {
    pinoPath = require.resolve('pino');
  } catch (e) {
    // Pino is optional; Baileys may provide its own logger.
  }
}

if (!fs.existsSync(baileysPath)) {
  console.error('Error: Baileys module not found at:', baileysPath);
  process.exit(1);
}

const baileys = await import(pathToFileURL(baileysPath).href);
const makeWASocket = baileys.default || baileys.makeWASocket;
const { useMultiFileAuthState, DisconnectReason, fetchLatestBaileysVersion } = baileys;

let pinoLogger = null;
if (fs.existsSync(pinoPath)) {
  try {
    const pino = require(pinoPath);
    pinoLogger = pino({ level: 'silent' });
  } catch (e) {
    // optional silent logger
  }
}

// Working paths
const projectDir = process.env.ASSISTANT_PROJECT_DIR || process.cwd();
const dataDir = process.env.DATA_DIR || path.join(projectDir, 'data');
const authDir = process.env.WHATSAPP_AUTH_DIR || path.join(dataDir, 'whatsapp_auth');
const stateFile = path.join(dataDir, 'whatsapp_state.json');
const pidFile = path.join(dataDir, 'whatsapp_bridge.pid');
const qrScript = process.env.QR_PROCESSOR_PATH || path.join(projectDir, 'app', 'services', 'qr_processor.py');
const webApiPort = process.env.PORT || '8080';
const allowedOwnerIds = new Set(
  (process.env.WHATSAPP_OWNER_ALLOWLIST || '')
    .split(',')
    .map((id) => id.replace(/[^0-9]/g, ''))
    .filter(Boolean),
);
let activeSocket = null;
let connectionReady = false;
let connectionStatus = 'connecting';
let connectedAccountIds = new Set();
let latestOwnerJid = (() => {
  try {
    if (fs.existsSync(stateFile)) {
      const data = JSON.parse(fs.readFileSync(stateFile, 'utf8'));
      return data.latest_owner_jid || null;
    }
  } catch (e) {}
  return null;
})();
const bridgeStartedAt = Math.floor(Date.now() / 1000);

function normalizeWhatsAppId(jid) {
  return String(jid || '')
    .split('@')[0]
    .split(':')[0]
    .replace(/[^0-9]/g, '');
}

if (allowedOwnerIds.size === 0) {
  console.error('WHATSAPP_OWNER_ALLOWLIST is required; refusing to process private messages.');
  process.exit(1);
}

// Terminate any previous instance to avoid Baileys auth collisions
if (fs.existsSync(pidFile)) {
  try {
    const oldPid = parseInt(fs.readFileSync(pidFile, 'utf8').trim(), 10);
    if (oldPid && oldPid !== process.pid) {
      try { process.kill(oldPid, 'SIGKILL'); } catch (e) {}
      try { execFileSync('taskkill', ['/F', '/PID', String(oldPid)], { stdio: 'ignore' }); } catch (e) {}
    }
  } catch (e) {}
}
try {
  fs.mkdirSync(path.dirname(pidFile), { recursive: true });
  fs.writeFileSync(pidFile, String(process.pid), 'utf8');
} catch (e) {}

process.on('exit', () => {
  try {
    if (fs.existsSync(pidFile) && fs.readFileSync(pidFile, 'utf8').trim() === String(process.pid)) {
      fs.unlinkSync(pidFile);
    }
  } catch (e) {}
});

// Track sent messages to avoid any self-loops
const sentMessageIds = new Set();
const processedMessageIds = new Set();
const pythonExecutable = process.env.PYTHON || (process.platform === 'win32' ? 'python' : 'python3');

function updateState(newState) {
  try {
    const current = fs.existsSync(stateFile) ? JSON.parse(fs.readFileSync(stateFile, 'utf8')) : {};
    const merged = { ...current, ...newState, last_updated: new Date().toISOString() };
    fs.mkdirSync(path.dirname(stateFile), { recursive: true });
    fs.writeFileSync(stateFile, JSON.stringify(merged, null, 2), 'utf8');
  } catch (err) {
    console.error('Failed to update state file:', err.message);
  }
}

async function startWhatsAppBridge() {
  connectionStatus = 'connecting';
  console.log('\n===================================================');
  console.log('  OpenClaw WhatsApp Baileys Gateway Bridge');
  console.log('===================================================');
  console.log('  Auth Directory:', authDir);
  console.log('  FastAPI Target: http://127.0.0.1:' + webApiPort);
  console.log('---------------------------------------------------\n');

  const { state, saveCreds } = await useMultiFileAuthState(authDir);
  const { version } = await fetchLatestBaileysVersion();

  const socketConfig = {
    version,
    auth: state,
    printQRInTerminal: false,
    syncFullHistory: false,
    browser: ['OpenClaw Assistant', 'Chrome', '120.0.0.0']
  };

  if (pinoLogger) {
    socketConfig.logger = pinoLogger;
  }

  const sock = makeWASocket(socketConfig);
  activeSocket = sock;

  if (!globalThis.whatsappControlServer) {
    globalThis.whatsappControlServer = http.createServer(async (req, res) => {
      if (req.method === 'GET' && req.url === '/health') {
        const rawConnectedNumber = (activeSocket?.user?.id || '').split(':')[0].split('@')[0];
        const connectedNumber = connectionReady && rawConnectedNumber
          ? `+${rawConnectedNumber}`
          : null;
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({
          status: connectionStatus,
          connected_number: connectedNumber,
        }));
        return;
      }

      if (req.method !== 'POST' || req.url !== '/send') {
        res.writeHead(404);
        res.end();
        return;
      }

      let body = '';
      for await (const chunk of req) {
        body += chunk;
        if (body.length > 8192) {
          res.writeHead(413, { 'Content-Type': 'application/json' });
          res.end(JSON.stringify({ error: 'Request is too large.' }));
          return;
        }
      }

      let payload;
      try {
        payload = JSON.parse(body);
      } catch {
        res.writeHead(400, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ error: 'Invalid JSON.' }));
        return;
      }

      const recipient = String(payload.recipient || '').replace(/[^0-9]/g, '');
      const text = typeof payload.message === 'string' ? payload.message.trim() : '';
      if (!allowedOwnerIds.has(recipient)) {
        res.writeHead(403, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ error: 'Recipient is not on the owner allowlist.' }));
        return;
      }
      if (!text || text.length > 4000) {
        res.writeHead(400, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ error: 'Message must contain 1 to 4000 characters.' }));
        return;
      }
      if (!connectionReady || !activeSocket) {
        res.writeHead(503, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ error: 'WhatsApp is not connected.' }));
        return;
      }

      let targetJid;
      if (allowedOwnerIds.has(recipient)) {
        targetJid = latestOwnerJid || (recipient.length > 13 ? `${recipient}@lid` : `${recipient}@s.whatsapp.net`);
      } else {
        targetJid = `${recipient}@s.whatsapp.net`;
      }

      try {
        const sent = await activeSocket.sendMessage(targetJid, { text });
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ success: true, message_id: sent?.key?.id || null }));
      } catch (error) {
        console.error('WhatsApp allowlisted send failed:', error.message);
        res.writeHead(502, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ error: 'WhatsApp could not send the message.' }));
      }
    });
    globalThis.whatsappControlServer.listen(
      Number(process.env.WHATSAPP_BRIDGE_CONTROL_PORT || 8081),
      '127.0.0.1',
    );
  }

  sock.ev.on('creds.update', saveCreds);

  sock.ev.on('connection.update', async (update) => {
    const { connection, lastDisconnect, qr } = update;

    if (qr) {
      connectionStatus = 'waiting_qr_scan';
      try {
        execFileSync(pythonExecutable, [qrScript, qr], { stdio: 'inherit' });
      } catch (err) {
        console.log('\nScan this WhatsApp QR:\n', qr);
        updateState({ status: 'waiting_qr_scan', qr_raw: qr });
      }
    }

    if (connection === 'close') {
      connectionReady = false;
      connectionStatus = 'disconnected';
      const statusCode = lastDisconnect?.error?.output?.statusCode;
      const shouldReconnect = statusCode !== DisconnectReason.loggedOut;
      console.log(`\n[WhatsApp Status] Connection closed (code: ${statusCode}). Reconnecting: ${shouldReconnect}`);
      
      updateState({ status: 'disconnected' });

      if (shouldReconnect) {
        setTimeout(startWhatsAppBridge, 3000);
      } else {
        console.log('WhatsApp logged out. Please delete data/whatsapp_auth and re-link.');
      }
    } else if (connection === 'open') {
      connectionReady = true;
      connectionStatus = 'connected';
      const rawUser = sock.user?.id || '';
      const cleanPhone = rawUser.split(':')[0].split('@')[0];
      const displayName = sock.user?.name || `+${cleanPhone}`;
      connectedAccountIds = new Set([
        cleanPhone,
        normalizeWhatsAppId(sock.user?.lid),
        normalizeWhatsAppId(sock.user?.jid),
        normalizeWhatsAppId(sock.user?.id),
      ].filter(Boolean));

      console.log('\n' + '='.repeat(54));
      console.log('  âœ… WHATSAPP CONNECTED SUCCESSFULLY!');
      console.log(`  Account: +${cleanPhone} (${displayName})`);
      console.log('  AI Assistant is actively monitoring for messages...');
      console.log('='.repeat(54) + '\n');

      updateState({
        status: 'connected',
        connected_number: `+${cleanPhone}`,
        qr_raw: null,
        qr_image: null
      });
    }
  });

  sock.ev.on('messages.upsert', async ({ messages, type }) => {
    console.log(`[WhatsApp] Message upsert received (type=${type}, count=${messages.length}).`);

    for (const msg of messages) {
      const remoteJid = msg.key?.remoteJid || '';
      const remoteCleanNumber = normalizeWhatsAppId(remoteJid);
      const isConnectedAccount = connectedAccountIds.has(remoteCleanNumber);
      if (!shouldProcessMessageUpsert({
        type,
        message: msg,
        isConnectedAccount,
        bridgeStartedAt,
      })) {
        console.log(
          `[WhatsApp] Ignored message upsert (type=${type}, connected_account=${isConnectedAccount}, from_me=${msg.key?.fromMe === true}).`,
        );
        continue;
      }

      if (!msg.message) {
        console.log('[WhatsApp] Accepted message has no content payload.');
        continue;
      }
      const msgId = msg.key.id;
      if (!msgId || sentMessageIds.has(msgId) || processedMessageIds.has(msgId)) continue;

      if (!remoteJid || remoteJid === 'status@broadcast' || remoteJid.endsWith('@g.us')) {
        continue; // Ignore status broadcasts and WhatsApp groups
      }

      const candidateSenders = [
        remoteCleanNumber,
        normalizeWhatsAppId(msg.key?.senderPn),
        normalizeWhatsAppId(msg.key?.participantPn),
        normalizeWhatsAppId(msg.key?.participant),
        normalizeWhatsAppId(msg.key?.senderLid),
        normalizeWhatsAppId(msg.key?.participantLid),
      ].filter(Boolean);

      const isFromOwner = candidateSenders.some((id) => allowedOwnerIds.has(id)) || isConnectedAccount;

      // Only respond to configured owner IDs, never strangers or other contacts.
      if (!isFromOwner) {
        console.log(
          `[WhatsApp] Ignored message from a non-owner sender (remoteJid=${remoteJid}, candidates=${candidateSenders.join(',')}).`,
        );
        continue;
      }
      if (remoteJid && remoteJid !== latestOwnerJid && !remoteJid.endsWith('@g.us') && remoteJid !== 'status@broadcast') {
        latestOwnerJid = remoteJid;
        updateState({ latest_owner_jid: remoteJid });
      }
      processedMessageIds.add(msgId);
      if (processedMessageIds.size > 1000) {
        processedMessageIds.delete(processedMessageIds.values().next().value);
      }

      // Extract text content
      const text = msg.message.conversation ||
                   msg.message.extendedTextMessage?.text ||
                   msg.message.imageMessage?.caption ||
                   '';

      if (!text || !text.trim()) {
        console.log('[WhatsApp] Authorized message has no supported text content.');
        continue;
      }

      console.log('\nReceived an authorized WhatsApp text message.');

      // Forward to FastAPI Groq Webhook
      try {
        const ownerPhone = (process.env.WHATSAPP_PHONE_NUMBER || '').replace(/[^0-9]/g, '') || '923199463096';
        const senderPayload = candidateSenders.includes(ownerPhone)
          ? `+${ownerPhone}`
          : `+${candidateSenders[0] || remoteCleanNumber}`;

        const webhookUrl = `http://127.0.0.1:${webApiPort}/api/whatsapp/webhook`;
        const processingStartedAt = Date.now();
        const res = await fetch(webhookUrl, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            sender: senderPayload,
            message: text,
            message_id: msgId
          })
        });
        if (!res.ok) {
          throw new Error(`Assistant webhook returned HTTP ${res.status}`);
        }

        const data = await res.json();
        const processingTimeMs = Date.now() - processingStartedAt;
        if (data?.result?.duplicate) {
          console.log(`[WhatsApp] Duplicate delivery ignored (${processingTimeMs} ms).`);
          continue;
        }

        const replyText = data?.result?.response;

        if (replyText) {
          const sendStartedAt = Date.now();
          const sent = await sock.sendMessage(remoteJid, { text: replyText });
          if (sent?.key?.id) {
            sentMessageIds.add(sent.key.id);
            if (sentMessageIds.size > 1000) {
              sentMessageIds.delete(sentMessageIds.values().next().value);
            }
          }
          console.log(
            `[WhatsApp] Reply delivered to ${remoteJid} (processing ${processingTimeMs} ms; send ${Date.now() - sendStartedAt} ms).`,
          );
        } else {
          console.warn('Assistant webhook returned no reply text.');
        }
      } catch (err) {
        console.error('Error forwarding message to Assistant webhook:', err.message);
      }
    }
  });
}

startWhatsAppBridge().catch((err) => {
  console.error('Fatal WhatsApp Bridge error:', err);
});
