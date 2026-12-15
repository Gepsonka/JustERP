import { createServer, type Server, type Socket } from "node:net";

/**
 * Minimal SMTP sink for the live auth flows: accepts every message the
 * auth sidecar sends (no TLS, no auth; loopback only) and keeps it in
 * memory, so a spec can follow the invitation, recovery and verification
 * links exactly as a person would follow them from their inbox.
 */
export interface SinkMessage {
  to: string[];
  data: string;
}

export class SmtpSink {
  readonly messages: SinkMessage[] = [];
  private server: Server | null = null;

  async start(port: number): Promise<void> {
    this.server = createServer((socket) => this.session(socket));
    await new Promise<void>((resolve, reject) => {
      this.server?.once("error", reject);
      this.server?.listen(port, "127.0.0.1", () => resolve());
    });
  }

  async close(): Promise<void> {
    await new Promise<void>((resolve) => {
      if (this.server === null) resolve();
      else this.server.close(() => resolve());
    });
  }

  /** The first link in the newest message to `to` (waits up to 15 s). */
  async linkFor(to: string): Promise<string> {
    const deadline = Date.now() + 15_000;
    while (Date.now() < deadline) {
      const message = [...this.messages].reverse().find((item) => item.to.includes(to));
      const link =
        message === undefined ? undefined : /https?:\/\/\S+/.exec(unfold(message.data))?.[0];
      if (link !== undefined) return link;
      await new Promise((resolve) => setTimeout(resolve, 200));
    }
    throw new Error(`no mail with a link reached ${to}`);
  }

  private session(socket: Socket): void {
    let buffer = "";
    let inData = false;
    let current: SinkMessage = { to: [], data: "" };
    const reply = (line: string): void => {
      socket.write(`${line}\r\n`);
    };
    reply("220 justerp-e2e-sink");
    socket.on("data", (chunk) => {
      buffer += chunk.toString("utf8");
      for (;;) {
        if (inData) {
          const end = buffer.indexOf("\r\n.\r\n");
          if (end < 0) return;
          current.data = buffer.slice(0, end);
          buffer = buffer.slice(end + 5);
          this.messages.push(current);
          current = { to: [], data: "" };
          inData = false;
          reply("250 queued");
          continue;
        }
        const newline = buffer.indexOf("\r\n");
        if (newline < 0) return;
        const line = buffer.slice(0, newline);
        buffer = buffer.slice(newline + 2);
        const verb = line.slice(0, 4).toUpperCase();
        if (verb === "EHLO" || verb === "HELO") reply("250 justerp-e2e-sink");
        else if (verb === "RCPT") {
          const address = /<([^>]+)>/.exec(line)?.[1];
          if (address !== undefined) current.to.push(address.toLowerCase());
          reply("250 ok");
        } else if (verb === "DATA") {
          inData = true;
          reply("354 end with <CRLF>.<CRLF>");
        } else if (verb === "QUIT") {
          reply("221 bye");
          socket.end();
          return;
        } else reply("250 ok");
      }
    });
  }
}

/** Undo quoted-printable soft line breaks and escapes in a mail body. */
function unfold(data: string): string {
  return data
    .replace(/=\r?\n/g, "")
    .replace(/=([0-9A-F]{2})/g, (_match, hex: string) => String.fromCharCode(parseInt(hex, 16)));
}
