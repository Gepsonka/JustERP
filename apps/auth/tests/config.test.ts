/** Settings parsing: required values fail at start-up with their name. */
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { DEFAULT_PORT, exampleSecrets, loadSettings } from "../src/config.ts";

const BASE = {
  AUTH_PUBLIC_URL: "https://erp.example.com/",
  AUTH_DATABASE_URL: "postgresql://erp_auth@db/postgres",
  AUTH_SECRET: "secret",
  JWT_ISS: "https://erp.example.com/auth",
  JWT_AUD: "authenticated",
};

describe("loadSettings", () => {
  it("applies the defaults", () => {
    const settings = loadSettings(BASE);
    expect(settings).toMatchObject({
      port: DEFAULT_PORT,
      publicUrl: "https://erp.example.com",
      webUrl: "https://erp.example.com",
      basePath: "/auth",
      internalSecret: "",
      signupEnabled: false,
      requireEmailVerification: true,
      signInRateLimit: 10,
      smtp: null,
      trustedOrigins: ["https://erp.example.com"],
    });
  });

  it.each(["AUTH_PUBLIC_URL", "AUTH_DATABASE_URL", "AUTH_SECRET", "JWT_ISS", "JWT_AUD"])(
    "requires %s",
    (name) => {
      expect(() => loadSettings({ ...BASE, [name]: "" })).toThrow(`${name} is not configured`);
    },
  );

  it("parses SMTP, flags and extra origins", () => {
    const settings = loadSettings({
      ...BASE,
      AUTH_WEB_URL: "https://app.example.com",
      AUTH_TRUSTED_ORIGINS: "https://admin.example.com, https://app.example.com/",
      AUTH_SIGNUP_ENABLED: "yes",
      JUSTERP_SMTP_HOST: "smtp.example.com",
      JUSTERP_SMTP_PORT: "2525",
      JUSTERP_SMTP_USE_STARTTLS: "false",
    });
    expect(settings.trustedOrigins).toEqual([
      "https://app.example.com",
      "https://admin.example.com",
    ]);
    expect(settings.signupEnabled).toBe(true);
    expect(settings.smtp).toMatchObject({
      host: "smtp.example.com",
      port: 2525,
      useStartTls: false,
    });
  });

  it("rejects a malformed flag", () => {
    expect(() => loadSettings({ ...BASE, AUTH_SIGNUP_ENABLED: "maybe" })).toThrow(
      "AUTH_SIGNUP_ENABLED must be true or false",
    );
  });
});

describe("exampleSecrets", () => {
  it("names the secrets of .env.example that are still in use, and no other", () => {
    const lines = readFileSync(new URL("../../../.env.example", import.meta.url), "utf8");
    const example = Object.fromEntries(
      [...lines.matchAll(/^([A-Z][A-Z0-9_]*)=(.*)$/gm)].map((line) => [line[1], line[2]]),
    ) as Record<string, string>;
    expect(exampleSecrets(example)).toEqual(
      expect.arrayContaining(["AUTH_DATABASE_URL", "AUTH_INTERNAL_SECRET", "AUTH_SECRET"]),
    );
    expect(exampleSecrets(example)).not.toContain("AUTH_PUBLIC_URL");
    expect(
      exampleSecrets({
        AUTH_SECRET: "0f".repeat(32),
        AUTH_DATABASE_URL: "postgresql://erp_auth:x7Rw@db/justerp_identity",
        AUTH_INTERNAL_SECRET: undefined,
      }),
    ).toEqual([]);
  });
});

describe("listeners and proxies", () => {
  it("binds both listeners to loopback on separate ports by default", () => {
    expect(loadSettings(BASE)).toMatchObject({
      host: "127.0.0.1",
      internalHost: "127.0.0.1",
      port: 8001,
      internalPort: 8002,
      trustedProxies: [],
    });
  });

  it("parses trusted proxies and refuses one port for both listeners", () => {
    expect(
      loadSettings({ ...BASE, AUTH_TRUSTED_PROXIES: "10.0.0.0/8, 192.0.2.10" }).trustedProxies,
    ).toEqual(["10.0.0.0/8", "192.0.2.10"]);
    expect(() => loadSettings({ ...BASE, AUTH_PORT: "9000", AUTH_INTERNAL_PORT: "9000" })).toThrow(
      "AUTH_INTERNAL_PORT must differ from AUTH_PORT",
    );
  });

  it("rejects an invalid SMTP timeout", () => {
    expect(() =>
      loadSettings({ ...BASE, JUSTERP_SMTP_HOST: "smtp", JUSTERP_SMTP_TIMEOUT_SECONDS: "soon" }),
    ).toThrow("JUSTERP_SMTP_TIMEOUT_SECONDS must be a positive number");
  });
});
