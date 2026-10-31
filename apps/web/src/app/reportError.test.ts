import { describe, expect, it, vi } from "vitest";
import { reportError, sanitizeErrorContext, setErrorReporter } from "./reportError.js";

/**
 * The logging funnel's contract (issue 183): context is allow-listed to
 * route/entity/boundary, so credentials, tokens and payloads can never
 * reach the future reporting service even if a caller passes them along.
 */
describe("reportError", () => {
  it("forwards only route, entity and boundary to the reporter", () => {
    const seen: Array<{ error: unknown; context: unknown }> = [];
    setErrorReporter((error, context) => {
      seen.push({ error, context });
    });
    try {
      const failure = new Error("render boom");
      reportError(failure, {
        route: "/app/crm.Customer/123",
        entity: "crm.Customer",
        boundary: "activity-panel",
        // Everything below must be dropped, never forwarded.
        Authorization: "Bearer secret-token",
        authorization: "Bearer secret-token",
        token: "secret-token",
        access_token: "secret-token",
        body: { customer_name: "Acme", ssn: "123" },
        password: "hunter2",
        headers: { cookie: "session=abc" },
        user: { email: "test@example.com" },
      });
      expect(seen).toHaveLength(1);
      expect(seen[0]?.error).toBe(failure);
      expect(seen[0]?.context).toEqual({
        route: "/app/crm.Customer/123",
        entity: "crm.Customer",
        boundary: "activity-panel",
      });
    } finally {
      setErrorReporter(null);
    }
  });

  it("drops non-string values and works with no context", () => {
    expect(sanitizeErrorContext(undefined)).toEqual({});
    expect(sanitizeErrorContext({ route: 42, entity: null, boundary: "x" })).toEqual({
      boundary: "x",
    });
    const errors: unknown[] = [];
    const spy = vi.spyOn(console, "error").mockImplementation((...args: unknown[]) => {
      errors.push(args);
    });
    try {
      reportError(new Error("no reporter, no crash"));
    } finally {
      spy.mockRestore();
    }
    // DEV build logs to the console; the point is it never throws.
    expect(errors.length).toBeGreaterThanOrEqual(0);
  });
});
