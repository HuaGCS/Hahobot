/**
 * WhatsApp client wrapper using Baileys.
 * Based on OpenClaw's working implementation.
 */

/* eslint-disable @typescript-eslint/no-explicit-any */
import makeWASocket, {
  DisconnectReason,
  type WAMessage,
  type WAMessageContent,
  jidNormalizedUser,
  useMultiFileAuthState,
  fetchLatestBaileysVersion,
  makeCacheableSignalKeyStore,
  downloadMediaMessage,
  extractMessageContent as baileysExtractMessageContent,
} from '@whiskeysockets/baileys';

import { Boom } from '@hapi/boom';
import { HttpsProxyAgent } from 'https-proxy-agent';
import qrcode from 'qrcode-terminal';
import pino from 'pino';
import { SocksProxyAgent } from 'socks-proxy-agent';
import { ProxyAgent as UndiciProxyAgent } from 'undici';
import { basename } from 'path';
import { readOutboundMedia, writeInboundMedia } from './media.js';

const VERSION = '0.1.0';

export interface InboundMessage {
  id: string;
  sender: string;
  pn: string;
  participant?: string;
  participantAlt?: string;
  content: string;
  timestamp: number;
  isGroup: boolean;
  wasMentioned?: boolean;
  media?: string[];
}

export interface WhatsAppClientOptions {
  authDir: string;
  mediaRoots: string[];
  onMessage: (msg: InboundMessage) => void;
  onQR: (qr: string) => void;
  onStatus: (status: string) => void;
}

export class WhatsAppClient {
  private sock: any = null;
  private options: WhatsAppClientOptions;
  private reconnectTimer?: ReturnType<typeof setTimeout>;
  private generation = 0;
  private static readonly FALLBACK_BAILEYS_VERSION: [number, number, number] = [2, 3000, 1033846690];

  constructor(options: WhatsAppClientOptions) {
    this.options = options;
  }

  private configuredProxyUrl(): string | undefined {
    const proxyUrl = process.env.https_proxy || process.env.HTTPS_PROXY ||
      process.env.http_proxy || process.env.HTTP_PROXY ||
      process.env.all_proxy || process.env.ALL_PROXY;
    return proxyUrl?.trim() || undefined;
  }

  private redactProxyUrl(proxyUrl: string): string {
    return proxyUrl.replace(/:\/\/([^:@]+):([^@]+)@/, '://$1:***@');
  }

  private createProxyAgents(proxyUrl: string): { agent: any; fetchAgent: any } | null {
    try {
      const agent = proxyUrl.startsWith('socks')
        ? new SocksProxyAgent(proxyUrl)
        : new HttpsProxyAgent(proxyUrl);
      const fetchAgent = new UndiciProxyAgent(proxyUrl);
      return { agent, fetchAgent };
    } catch (error) {
      console.error('Failed to create proxy agent:', error);
      return null;
    }
  }

  private async resolveBaileysVersion(proxyUrl?: string): Promise<[number, number, number]> {
    try {
      const { version } = await fetchLatestBaileysVersion();
      console.log(`Using Baileys version: ${version.join('.')}`);
      return version;
    } catch (error) {
      const fallback = WhatsAppClient.FALLBACK_BAILEYS_VERSION;
      console.warn(
        `Falling back to bundled Baileys version ${fallback.join('.')} after version lookup failed${proxyUrl ? ' while proxying' : ''}:`,
        error,
      );
      return fallback;
    }
  }

  private wasMentioned(message: WAMessageContent): boolean {
    const candidates = [
      message.extendedTextMessage?.contextInfo?.mentionedJid,
      message.imageMessage?.contextInfo?.mentionedJid,
      message.videoMessage?.contextInfo?.mentionedJid,
      message.documentMessage?.contextInfo?.mentionedJid,
      message.audioMessage?.contextInfo?.mentionedJid,
    ];
    const mentioned = candidates.flatMap((items) => (Array.isArray(items) ? items : []));
    if (mentioned.length === 0) return false;

    const selfIds = new Set(
      [this.sock?.user?.id, this.sock?.user?.lid, this.sock?.user?.jid]
        .map(jidNormalizedUser)
        .filter(Boolean),
    );
    return mentioned.some((jid: string) => selfIds.has(jidNormalizedUser(jid)));
  }

  async connect(): Promise<void> {
    await this.openSocket(++this.generation);
  }

  private scheduleReconnect(generation: number): void {
    if (generation !== this.generation || this.reconnectTimer) return;
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = undefined;
      void this.openSocket(generation).catch((error) => {
        console.error('Failed to reconnect to WhatsApp:', error);
        this.scheduleReconnect(generation);
      });
    }, 5000);
  }

  private async openSocket(generation: number): Promise<void> {
    const logger = pino({ level: 'silent' });
    const { state, saveCreds } = await useMultiFileAuthState(this.options.authDir);
    const proxyUrl = this.configuredProxyUrl();
    const version = await this.resolveBaileysVersion(proxyUrl);
    if (generation !== this.generation) return;
    const proxyAgents = proxyUrl ? this.createProxyAgents(proxyUrl) : null;

    if (proxyUrl) {
      console.log(`Using WhatsApp proxy: ${this.redactProxyUrl(proxyUrl)}`);
    }

    // Create socket following OpenClaw's pattern
    const socketOptions: any = {
      auth: {
        creds: state.creds,
        keys: makeCacheableSignalKeyStore(state.keys, logger),
      },
      version,
      logger,
      printQRInTerminal: false,
      browser: ['hahobot', 'cli', VERSION],
      syncFullHistory: false,
      markOnlineOnConnect: false,
    };

    if (proxyAgents) {
      socketOptions.agent = proxyAgents.agent;
      socketOptions.fetchAgent = proxyAgents.fetchAgent;
    }

    const socket = makeWASocket(socketOptions);
    this.sock = socket;

    // Handle WebSocket errors
    if (this.sock.ws && typeof this.sock.ws.on === 'function') {
      this.sock.ws.on('error', (err: Error) => {
        console.error('WebSocket error:', err.message);
      });
    }

    // Handle connection updates
    socket.ev.on('connection.update', (update: any) => {
      if (socket !== this.sock) return;
      const { connection, lastDisconnect, qr } = update;

      if (qr) {
        // Display QR code in terminal
        console.log('\n📱 Scan this QR code with WhatsApp (Linked Devices):\n');
        qrcode.generate(qr, { small: true });
        this.options.onQR(qr);
      }

      if (connection === 'close') {
        const statusCode = (lastDisconnect?.error as Boom)?.output?.statusCode;
        const shouldReconnect = statusCode !== DisconnectReason.loggedOut;

        console.log(`Connection closed. Status: ${statusCode}, Will reconnect: ${shouldReconnect}`);
        this.sock = null;
        this.options.onStatus('disconnected');

        if (shouldReconnect) this.scheduleReconnect(generation);
      } else if (connection === 'open') {
        console.log('✅ Connected to WhatsApp');
        this.options.onStatus('connected');
      }
    });

    // Save credentials on update
    socket.ev.on('creds.update', saveCreds);

    // Handle incoming messages
    socket.ev.on('messages.upsert', async ({ messages, type }) => {
      if (type !== 'notify') return;
      for (const msg of messages) {
        if (socket !== this.sock) return;
        await this.handleInbound(msg);
      }
    });
  }

  private async handleInbound(msg: WAMessage): Promise<void> {
    const chat = msg.key.remoteJid;
    if (!chat || msg.key.fromMe || chat === 'status@broadcast') return;
    const isGroup = chat.endsWith('@g.us');
    const { participant, participantAlt } = msg.key;
    if (isGroup && !participant && !participantAlt) return;

    const message = baileysExtractMessageContent(msg.message);
    if (!message) return;
    let content = this.getTextContent(message) || '';
    const attachment = message.imageMessage || message.documentMessage ||
      message.videoMessage || message.audioMessage;
    const path = attachment && await this.downloadMedia(
      msg, attachment.mimetype ?? undefined, message.documentMessage?.fileName ?? undefined,
    );
    if (!content && !path) {
      if (message.imageMessage) content = '[Image]';
      else if (message.documentMessage) content = '[Document]';
      else if (message.videoMessage) content = '[Video]';
      else return;
    }

    this.options.onMessage({
      id: msg.key.id || '',
      sender: chat,
      pn: isGroup ? '' : msg.key.remoteJidAlt || '',
      content,
      timestamp: Number(msg.messageTimestamp ?? 0),
      isGroup,
      ...(isGroup ? { participant: participant ?? undefined, participantAlt, wasMentioned: this.wasMentioned(message) } : {}),
      ...(path ? { media: [path] } : {}),
    });
  }

  private async downloadMedia(msg: WAMessage, mimetype?: string, fileName?: string): Promise<string | null> {
    try {
      const buffer = await downloadMediaMessage(msg, 'buffer', {}) as Buffer;
      return await writeInboundMedia(this.options.authDir, buffer, mimetype, fileName);
    } catch (err) {
      console.error('Failed to download media:', err);
      return null;
    }
  }

  private getTextContent(message: WAMessageContent): string | null {
    // Text message
    if (message.conversation) {
      return message.conversation;
    }

    // Extended text (reply, link preview)
    if (message.extendedTextMessage?.text) {
      return message.extendedTextMessage.text;
    }

    // Image with optional caption
    if (message.imageMessage) {
      return message.imageMessage.caption || '';
    }

    // Video with optional caption
    if (message.videoMessage) {
      return message.videoMessage.caption || '';
    }

    // Document with optional caption
    if (message.documentMessage) {
      return message.documentMessage.caption || '';
    }

    // Voice/Audio message
    if (message.audioMessage) {
      return `[Voice Message]`;
    }

    return null;
  }

  async sendMessage(to: string, text: string): Promise<void> {
    if (!this.sock) {
      throw new Error('Not connected');
    }

    await this.sock.sendMessage(to, { text });
  }

  async sendMedia(
    to: string,
    filePath: string,
    mimetype: string,
    caption?: string,
    fileName?: string,
  ): Promise<void> {
    if (!this.sock) {
      throw new Error('Not connected');
    }

    const buffer = await readOutboundMedia(filePath, this.options.mediaRoots);
    const category = mimetype.split('/')[0];

    if (category === 'image') {
      await this.sock.sendMessage(to, { image: buffer, caption: caption || undefined, mimetype });
    } else if (category === 'video') {
      await this.sock.sendMessage(to, { video: buffer, caption: caption || undefined, mimetype });
    } else if (category === 'audio') {
      await this.sock.sendMessage(to, { audio: buffer, mimetype });
    } else {
      const name = fileName || basename(filePath);
      await this.sock.sendMessage(to, { document: buffer, mimetype, fileName: name });
    }
  }

  async disconnect(): Promise<void> {
    ++this.generation;
    clearTimeout(this.reconnectTimer);
    this.reconnectTimer = undefined;
    const socket = this.sock;
    this.sock = null;
    socket?.end(undefined);
  }
}
