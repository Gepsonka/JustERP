import { afterEach, describe, expect, it, vi } from "vitest";
import {
  dateOfDay,
  dayOf,
  dayOfDate,
  fromLocalInput,
  hasSeconds,
  isSkipped,
  offsetNote,
  parseMoment,
  setTimeZone,
  startOfLocalDay,
  timeZone,
  today,
  toLocalInput,
} from "../src/moments.js";

const inZone = (zone: string): void => void vi.stubEnv("TZ", zone);
afterEach(() => {
  setTimeZone(null);
  vi.unstubAllEnvs();
  vi.useRealTimers();
});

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

  it("stays in its half when the hour is typed again, through other times", () => {
    inZone("Europe/Budapest");
    // Typing "02" over the hour passes through "00" on the way.
    for (const before of ["2026-10-25T00:30:00+00:00", "2026-10-25T01:30:00+00:00"]) {
      for (const hour of ["00", "04"]) {
        const between = fromLocalInput(`2026-10-25T${hour}:30`, before, before);
        expect(fromLocalInput("2026-10-25T02:30", between, before)).toBe(before);
      }
    }
  });

  it("is the first of the two when the value before was on another day", () => {
    inZone("Europe/Budapest");
    const winter = "2026-01-15T01:30:00+00:00";
    expect(fromLocalInput("2026-10-25T02:30", winter)).toBe("2026-10-25T00:30:00+00:00");
    // From later on the same day it is the second: that is how one asks for it.
    const later = "2026-10-25T02:30:00+00:00";
    expect(shown(later)).toBe("2026-10-25T03:30");
    expect(fromLocalInput("2026-10-25T02:30", later)).toBe("2026-10-25T01:30:00+00:00");
    // The box was empty for a moment: the value before that still counts.
    expect(fromLocalInput("2026-10-25T02:50", null, later)).toBe("2026-10-25T01:50:00+00:00");
    expect(fromLocalInput("2026-10-25T02:50", winter, later)).toBe("2026-10-25T01:50:00+00:00");
  });

  it("has seconds where the person's clock shows some, whatever the device says", () => {
    // In the year 2 Budapest was 1:16:20 ahead, and Kolkata 5:53:28.
    setTimeZone("Europe/Budapest");
    const typed = parseMoment(fromLocalInput("0002-03-15T14:30"));
    for (const device of ["Europe/Budapest", "Asia/Kolkata", "America/New_York", "UTC"]) {
      inZone(device);
      expect(typed && hasSeconds(typed)).toBe(false);
      expect(hasSeconds(new Date("2026-01-01T10:00:30Z"))).toBe(true);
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

describe("the person's zone", () => {
  it("wins over the device's, which comes back without it", () => {
    inZone("America/New_York");
    setTimeZone("Asia/Kolkata");
    expect(timeZone()).toBe("Asia/Kolkata");
    expect(shown("2026-01-15T10:00:00Z")).toBe("2026-01-15T15:30");
    expect(fromLocalInput("2026-01-15T15:30")).toBe("2026-01-15T10:00:00+00:00");
    setTimeZone(null);
    expect(timeZone()).toBe("America/New_York");
    expect(shown("2026-01-15T10:00:00Z")).toBe("2026-01-15T05:00");
  });

  it("is the device's when this browser does not know the name", () => {
    inZone("Europe/Budapest");
    setTimeZone("Mars/Olympus");
    expect(timeZone()).toBe("Europe/Budapest");
  });

  it("decides which day it is", () => {
    vi.useFakeTimers({ now: new Date("2026-12-31T23:30:00Z") });
    setTimeZone("Europe/Budapest");
    expect(today()).toBe("2027-01-01");
    expect(dayOf(new Date())).toBe("2027-01-01");
    setTimeZone("America/New_York");
    expect(today()).toBe("2026-12-31");
  });
});

/** The same cases as in packages/erp-core/tests/test_time_zones.py. */
describe("when the clocks change", () => {
  it.each([
    ["Europe/Budapest", "2026-03-29T01:59", "2026-03-29T00:59", false],
    ["Europe/Budapest", "2026-03-29T02:30", "2026-03-29T01:30", true],
    ["Europe/Budapest", "2026-03-29T03:00", "2026-03-29T01:00", false],
    ["Australia/Adelaide", "2026-10-04T02:30", "2026-10-03T17:00", true],
    ["Australia/Adelaide", "2026-10-04T03:30", "2026-10-03T17:00", false],
    // Its clocks change by half an hour.
    ["Australia/Lord_Howe", "2026-10-04T02:15", "2026-10-03T15:45", true],
  ])("a missing time moves on by the gap in %s: %s", (zone, text, utc, skipped) => {
    setTimeZone(zone);
    expect(fromLocalInput(text)).toBe(`${utc}:00+00:00`);
    expect(isSkipped(text)).toBe(skipped);
  });

  it.each([
    ["Europe/Budapest", "2026-10-25T02:30", "2026-10-25T00:30", "UTC+2", "UTC+1"],
    ["Australia/Adelaide", "2026-04-05T02:30", "2026-04-04T16:00", "UTC+10:30", "UTC+9:30"],
    ["America/New_York", "2026-11-01T01:30", "2026-11-01T05:30", "UTC-4", "UTC-5"],
  ])("a time that comes twice is the first one in %s", (zone, text, utc, first, second) => {
    setTimeZone(zone);
    expect(fromLocalInput(text)).toBe(`${utc}:00+00:00`);
    const moment = new Date(`${utc}Z`);
    expect(offsetNote(moment)).toBe(first);
    const later = new Date(moment.getTime() + 3_600_000);
    expect(toLocalInput(later)).toBe(text);
    expect(offsetNote(later)).toBe(second);
    expect(offsetNote(new Date(moment.getTime() - 3_600_000))).toBeNull();
    expect(offsetNote(new Date(moment.getTime() + 7_200_000))).toBeNull();
  });
});

describe("the days of a calendar", () => {
  it.each(["Europe/Budapest", "Africa/Cairo", "Pacific/Apia", "Pacific/Kiritimati"])(
    "are the same on every device: %s",
    (zone) => {
      inZone(zone);
      for (const day of ["2026-03-29", "2026-04-24", "2011-12-30", "0027-01-05"]) {
        const date = dateOfDay(day);
        expect(date && dayOfDate(date)).toBe(day);
      }
      const last = dateOfDay("2026-12-31");
      expect(last && dayOfDate(last, 1)).toBe("2027-01-01");
      expect(dateOfDay("2026-12-31T10:00")).toBeNull();
      expect(dateOfDay("")).toBeNull();
    },
  );
});
