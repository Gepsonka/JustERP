/** Settings parsing: required values fail at start-up with their name. */
import { describe, expect, it } from "vitest";
import { DEFAULT_PORT, loadSettings } from "../src/config.ts";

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
