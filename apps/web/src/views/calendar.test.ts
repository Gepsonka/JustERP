import { setTimeZone, type CalendarConfig, type EntityMeta } from "@justerp/engine";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  addDays,
  addMonths,
  currentDay,
  dayKeyOfDate,
  dayLabel,
  eventDayKey,
  eventTitle,
  groupEventsByDay,
  monthGrid,
  parseCalendarConfig,
  prefillForDay,
  visibleDays,
  weekDays,
} from "./calendar.js";

const CONFIG: CalendarConfig = {
  id: "cal_tasks",
  date_field: "due_date",
  title_field: "title",
  color_by: "priority",
};

const day = (key: string): Date => new Date(`${key}T00:00:00Z`);

const META = { title_field: "title" } as EntityMeta;

describe("parseCalendarConfig", () => {
  it("returns the calendar node of a layout", () => {
    expect(parseCalendarConfig([{ calendar: CONFIG }])).toEqual(CONFIG);
  });

  it("returns null when no calendar node exists", () => {
    expect(parseCalendarConfig([])).toBeNull();
    expect(parseCalendarConfig(null)).toBeNull();
    expect(parseCalendarConfig([{ field: { id: "f", field: "due_date" } }])).toBeNull();
  });
});

describe("day keys", () => {
  afterEach(() => {
    setTimeZone(null);
    vi.useRealTimers();
  });

  it("formats local day keys with zero padding", () => {
    expect(dayKeyOfDate(day("2026-05-01"))).toBe("2026-05-01");
    expect(prefillForDay(day("2026-05-01"))).toBe("2026-05-01");
  });

  it("keeps plain dates on their calendar day regardless of timezone", () => {
    // A bare YYYY-MM-DD is a calendar day, not an instant: it must not
    // shift when the viewer sits west or east of UTC.
    expect(eventDayKey("2026-05-01")).toBe("2026-05-01");
  });

  it.each([
    ["Europe/Budapest", "2026-05-02"],
    ["America/New_York", "2026-05-01"],
    ["Asia/Kolkata", "2026-05-02"],
  ])("maps timestamps to the day where the viewer is: %s", (zone, key) => {
    setTimeZone(zone);
    expect(eventDayKey("2026-05-01T22:30:00Z")).toBe(key);
    expect(eventDayKey("2026-05-01")).toBe("2026-05-01");
  });

  it("opens on the day it is where the viewer is", () => {
    vi.useFakeTimers({ now: new Date("2026-12-31T23:30:00Z") });
    setTimeZone("Europe/Budapest");
    expect(dayKeyOfDate(currentDay())).toBe("2027-01-01");
    setTimeZone("America/New_York");
    expect(dayKeyOfDate(currentDay())).toBe("2026-12-31");
  });

  it("rejects non-date values", () => {
    expect(eventDayKey(null)).toBeNull();
    expect(eventDayKey(undefined)).toBeNull();
    expect(eventDayKey("not a date")).toBeNull();
    expect(eventDayKey(20260501)).toBeNull();
  });
});

describe("month grid", () => {
  it("returns 6 Monday-first weeks of 7 cells", () => {
    const weeks = monthGrid(2026, 4);
    expect(weeks).toHaveLength(6);
    for (const week of weeks) {
      expect(week).toHaveLength(7);
    }
    // May 2026 starts on a Friday: first cell is Monday April 27.
    expect(weeks[0]?.[0]).toMatchObject({ key: "2026-04-27", inMonth: false });
    expect(weeks[0]?.[4]).toMatchObject({ key: "2026-05-01", inMonth: true });
    // Every cell's key matches its local date.
    for (const week of weeks) {
      for (const cell of week) {
        expect(cell.key).toBe(dayKeyOfDate(cell.date));
      }
    }
  });

  it("starts weeks on Monday even when the month starts on Sunday", () => {
    // February 2026 starts on a Sunday: the first row opens on Jan 26.
    const weeks = monthGrid(2026, 1);
    expect(weeks[0]?.[0]).toMatchObject({ key: "2026-01-26", inMonth: false });
    expect(weeks[0]?.[6]).toMatchObject({ key: "2026-02-01", inMonth: true });
  });

  it("marks the last day of a month ending mid-week", () => {
    // April 2026 ends Thursday the 30th.
    const weeks = monthGrid(2026, 3);
    const last = weeks[5]?.[6];
    expect(last).toMatchObject({ key: "2026-05-10", inMonth: false });
    const thirtieth = weeks.flat().find((cell) => cell.key === "2026-04-30");
    expect(thirtieth).toMatchObject({ inMonth: true });
  });
});

describe("week and visible days", () => {
  it("returns the Monday-to-Sunday week of the anchor", () => {
    // Wednesday 2026-05-06 → Mon 05-04 … Sun 05-10.
    const days = weekDays(day("2026-05-06"));
    expect(days.map(dayKeyOfDate)).toEqual([
      "2026-05-04",
      "2026-05-05",
      "2026-05-06",
      "2026-05-07",
      "2026-05-08",
      "2026-05-09",
      "2026-05-10",
    ]);
    // A Sunday anchor still resolves to the week it ends.
    expect(weekDays(day("2026-05-10")).map(dayKeyOfDate)[6]).toBe("2026-05-10");
  });

  it("resolves visible days per mode", () => {
    const anchor = day("2026-05-06");
    expect(visibleDays(anchor, "day")).toHaveLength(1);
    expect(visibleDays(anchor, "week")).toHaveLength(7);
    expect(visibleDays(anchor, "month")).toHaveLength(42);
  });
});

describe("moving through the calendar", () => {
  it.each(["Europe/Budapest", "Africa/Cairo", "Pacific/Apia", "America/New_York"])(
    "counts days and months without the clocks of the device: %s",
    (zone) => {
      vi.stubEnv("TZ", zone);
      try {
        expect(dayKeyOfDate(addDays(day("2026-03-28"), 2))).toBe("2026-03-30");
        expect(dayKeyOfDate(addDays(day("2026-04-23"), 1))).toBe("2026-04-24");
        // From a Monday and from a Sunday.
        expect(weekDays(day("2026-05-04")).map(dayKeyOfDate)[0]).toBe("2026-05-04");
        expect(weekDays(day("2026-05-10")).map(dayKeyOfDate)[0]).toBe("2026-05-04");
        // Samoa left this day out.
        expect(dayKeyOfDate(addDays(day("2011-12-29"), 1))).toBe("2011-12-30");
        expect(dayLabel(day("2011-12-30"), { day: "numeric" })).toContain("30");
        expect(dayKeyOfDate(addMonths(day("2026-12-05"), 1))).toBe("2027-01-05");
        expect(dayKeyOfDate(addMonths(day("2026-01-05"), -1))).toBe("2025-12-05");
        expect(
          monthGrid(2026, 9)
            .flat()
            .map(({ key }) => key)[30],
        ).toBe("2026-10-28");
      } finally {
        vi.unstubAllEnvs();
      }
    },
  );
});

describe("events", () => {
  const records = [
    { id: "a", title: "Write report", due_date: "2026-05-01" },
    { id: "b", title: "Review draft", due_date: "2026-05-01" },
    { id: "c", title: "No date" },
  ];

  it("groups events by calendar day, skipping dateless records", () => {
    const groups = groupEventsByDay(records, "due_date");
    expect([...groups.keys()]).toEqual(["2026-05-01"]);
    expect(groups.get("2026-05-01")).toHaveLength(2);
  });

  it("falls back through title field, name, then id", () => {
    expect(eventTitle({ id: "a", title: "Write report" }, META, CONFIG)).toBe("Write report");
    expect(eventTitle({ id: "a" }, META, CONFIG)).toBe("a");
    expect(
      eventTitle({ id: "a", name: "TASK-1" }, { title_field: undefined } as EntityMeta, {
        id: "cal",
        date_field: "due_date",
      }),
    ).toBe("TASK-1");
  });
});
