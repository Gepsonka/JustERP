import { afterEach, describe, expect, it, vi } from "vitest";
import { fromLocalInput, parseMoment, startOfLocalDay, toLocalInput } from "../src/moments.js";

const inZone = (zone: string): void => void vi.stubEnv("TZ", zone);
afterEach(() => vi.unstubAllEnvs());

function shown(value: string): string | null {
  const moment = parseMoment(value);
  return moment === null ? null : toLocalInput(moment);
}

describe("a stored moment", () => {
  it.each([
    ["Europe/Budapest", "2026-01-15T10:00:00+00:00", "2026-01-15T11:00"],
    ["Europe/Budapest", "2026-07-15T10:00:00+00:00", "2026-07-15T12:00"],
    ["America/New_York", "2026-01-15T03:00:00+00:00", "2026-01-14T22:00"],
    ["Asia/Kolkata", "2026-01-15T10:00:00Z", "2026-01-15T15:30"],
    // The offset is part of the value, not of the place it came from.
    ["Europe/Budapest", "2026-01-15T10:00:00+05:30", "2026-01-15T05:30"],
    ["Europe/Budapest", "2026-01-15T10:00:07.250000+00:00", "2026-01-15T11:00:07"],
  ])("shows in %s as local time: %s", (zone, value, text) => {
    inZone(zone);
    expect(shown(value)).toBe(text);
  });

  it.each(["2026-01-15T10:00", "2026-01-15T10:00:00", "2026-01-15 10:00:00.5"])(
    "is UTC without an offset, as in the API: %s",
    (value) => {
      inZone("Europe/Budapest");
      expect(shown(value)).toBe("2026-01-15T11:00");
    },
  );

  it("a day alone is midnight UTC", () => {
    inZone("America/New_York");
    expect(shown("2026-01-15")).toBe("2026-01-14T19:00");
  });

  it.each([null, undefined, "", "soon", 7])("is nothing for %s", (value) => {
    expect(parseMoment(value)).toBeNull();
  });
});

describe("a typed time", () => {
  it.each([
    ["Europe/Budapest", "2026-01-15T11:00", "2026-01-15T10:00:00+00:00"],
    ["Europe/Budapest", "2026-07-15T12:00", "2026-07-15T10:00:00+00:00"],
    ["America/New_York", "2026-01-14T22:00:09", "2026-01-15T03:00:09+00:00"],
    // Summer time starts: 02:30 does not exist, the clocks show 03:30.
    ["Europe/Budapest", "2026-03-29T02:30", "2026-03-29T01:30:00+00:00"],
    // Half a year number, while the person is still typing it.
    ["UTC", "0020-01-15T11:00", "0020-01-15T11:00:00+00:00"],
  ])("in %s: %s", (zone, text, stored) => {
    inZone(zone);
    expect(fromLocalInput(text)).toBe(stored);
  });

  it("stays in its half of the hour that comes twice", () => {
    inZone("Europe/Budapest");
    for (const [before, after] of [
      ["2026-10-25T00:30:00+00:00", "2026-10-25T00:45:00+00:00"],
      ["2026-10-25T01:30:00+00:00", "2026-10-25T01:45:00+00:00"],
    ]) {
      expect(shown(before ?? "")).toBe("2026-10-25T02:30");
      expect(fromLocalInput("2026-10-25T02:45", before)).toBe(after);
    }
  });

  it("takes the offset of its own day, not of the value before", () => {
    inZone("Europe/Budapest");
    expect(fromLocalInput("2026-07-15T12:00", "2026-01-15T10:00:00+00:00")).toBe(
      "2026-07-15T10:00:00+00:00",
    );
  });

  it("comes back as it was typed, all year round", () => {
    for (const zone of ["Europe/Budapest", "America/New_York", "Asia/Kolkata"]) {
      inZone(zone);
      for (let day = 1; day <= 365; day += 1) {
        const moment = new Date(Date.UTC(2026, 0, day, 11, 45)).toISOString();
        expect(parseMoment(fromLocalInput(shown(moment) ?? ""))?.toISOString()).toBe(moment);
      }
    }
  });

  it("is nothing without a full date", () => {
    expect(fromLocalInput("")).toBeNull();
  });

  it("a day starts at local midnight", () => {
    inZone("Europe/Budapest");
    expect(startOfLocalDay("2026-07-15")).toBe("2026-07-14T22:00:00+00:00");
  });
});
