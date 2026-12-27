import type { CommentItem } from "@justerp/engine";
import { describe, expect, it } from "vitest";
import { appendTimelineComment } from "./activity.js";

const comment = (id: string, body: string): CommentItem => ({
  id,
  body,
  author: { id: "user-1" },
  mentions: [],
  at: "2026-02-15T10:00:00Z",
  edited: false,
  edited_at: null,
});

describe("appendTimelineComment", () => {
  it("shows a comment once that the timeline was loaded with already", () => {
    // After a lost answer the timeline can know the comment before its author does.
    const first = appendTimelineComment(undefined, comment("c-1", "Call"));
    const second = appendTimelineComment(first, comment("c-2", "Call back"));
    const again = appendTimelineComment(second, comment("c-1", "Call"));
    expect(again.pages[0]?.items.map((item) => item.id)).toEqual(["comment:c-1", "comment:c-2"]);
  });
});
