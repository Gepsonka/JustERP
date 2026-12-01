/**
 * Outgoing mail (invitation, verification, recovery) over the deployment's
 * SMTP relay, configured with the same `JUSTERP_SMTP_*` settings as the
 * notifications worker. Without a relay the sidecar has no mailer, and the
 * endpoints that must send mail report themselves unavailable
 * (`ARCHITECTURE.md` §9.12) instead of pretending to deliver.
 */
import { createTransport } from "nodemailer";
import type { SmtpSettings } from "./config.ts";

export interface MailMessage {
  to: string;
  subject: string;
  text: string;
}

export interface Mailer {
  send(message: MailMessage): Promise<void>;
}

/** Thrown when a flow needs mail and no relay is configured. */
export class MailUnavailableError extends Error {
  constructor() {
    super("email delivery is not configured (JUSTERP_SMTP_HOST is unset)");
    this.name = "MailUnavailableError";
  }
}

const HEADER_INJECTION = /[\r\n]/;

/** Build the SMTP mailer, or null when no relay is configured. */
export function createMailer(smtp: SmtpSettings | null): Mailer | null {
  if (smtp === null) return null;
  const transport = createTransport({
    host: smtp.host,
    port: smtp.port,
    secure: false,
    requireTLS: smtp.useStartTls,
    ignoreTLS: !smtp.useStartTls,
    connectionTimeout: smtp.timeoutSeconds * 1000,
    socketTimeout: smtp.timeoutSeconds * 1000,
    ...(smtp.username === "" ? {} : { auth: { user: smtp.username, pass: smtp.password } }),
  });
  return {
    async send(message: MailMessage): Promise<void> {
      if (HEADER_INJECTION.test(message.to) || HEADER_INJECTION.test(message.subject)) {
        throw new Error("mail address or subject contains a line break");
      }
      await transport.sendMail({ from: smtp.fromAddress, ...message });
    },
  };
}

/** The mail texts the sidecar sends (plain text; links are the only payload). */
export const templates = {
  invitation(url: string): Omit<MailMessage, "to"> {
    return {
      subject: "You have been invited to JustERP",
      text: `You have been invited to JustERP.\n\nSet your password and join here:\n${url}\n\nThe link expires in 7 days. If you did not expect this invitation, ignore this email.\n`,
    };
  },
  recovery(url: string): Omit<MailMessage, "to"> {
    return {
      subject: "Reset your JustERP password",
      text: `A password reset was requested for your JustERP account.\n\nChoose a new password here:\n${url}\n\nThe link expires in 1 hour. If you did not ask for this, ignore this email.\n`,
    };
  },
  changeEmailConfirmation(newEmail: string, url: string): Omit<MailMessage, "to"> {
    return {
      subject: "Confirm the change of your JustERP email address",
      text: `A change of your JustERP sign-in address to ${newEmail} was requested.\n\nIf this was you, confirm here; we then send a link to the new address:\n${url}\n\nIf it was not you, do not follow the link, change your password and sign out everywhere.\n`,
    };
  },
  verification(url: string): Omit<MailMessage, "to"> {
    return {
      subject: "Confirm your JustERP email address",
      text: `Confirm this email address for your JustERP account:\n${url}\n\nIf you did not ask for this, ignore this email.\n`,
    };
  },
};
