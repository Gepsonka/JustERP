import { http, HttpResponse } from "msw";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { useSessionStore, type MentionableItem, type TimelineItem } from "@justerp/engine";
import { server } from "../test/msw/server.js";
import { renderWithProviders } from "../test/render.js";
import {
  ActivityPanel,
  applyMentionPick,
  formatChangeValue,
  formatRelativeTime,
  mentionQueryBeforeCursor,
  pruneMentions,
  readActivityOpen,
  renderCommentSegments,
  writeActivityOpen,
} from "./ActivityPanel.js";

const ENTITY = "crm.Customer";
const DOC = "11111111-1111-1111-1111-111111111111";

const PEOPLE: MentionableItem[] = [
  { id: "user-2", label: "Ada Lovelace" },
  { id: "user-3", label: "Alan Turing" },
];

const AT = "2026-10-31T11:58:00.000Z";

function item(partial: Partial<TimelineItem> & Pick<TimelineItem, "id" | "kind">): TimelineItem {
  return {
    action: "create",
    actor: { id: "user-2", label: "Ada Lovelace" },
    at: AT,
    ...partial,
  } as TimelineItem;
}

interface ActivityStubs {
  pages?: TimelineItem[][];
  people?: MentionableItem[];
  timelineStatus?: number;
  post?: (payload: { body: string; mentions: string[] }) => Record<string, unknown>;
  patchStatus?: number;
  deleteStatus?: number;
}

const seenPosts: { body: string; mentions: string[] }[] = [];

function useActivityStubs(stubs: ActivityStubs = {}): void {
  seenPosts.length = 0;
  const pages = stubs.pages ?? [[]];
  server.use(
    http.get(`/api/v1/resource/${ENTITY}/${DOC}/timeline`, ({ request }) => {
      if (stubs.timelineStatus !== undefined) {
        return HttpResponse.json({ title: "boom" }, { status: stubs.timelineStatus });
      }
      const url = new URL(request.url);
      const cursor = url.searchParams.get("cursor");
      const index = cursor === null ? 0 : Number(cursor);
      const items = pages[index] ?? [];
      return HttpResponse.json({
        items,
        next_cursor: index + 1 < pages.length ? String(index + 1) : null,
      });
    }),
    http.get(`/api/v1/resource/${ENTITY}/${DOC}/mentionable`, () => {
      return HttpResponse.json({ items: stubs.people ?? PEOPLE });
    }),
    http.post(`/api/v1/resource/${ENTITY}/${DOC}/comments`, async ({ request }) => {
      const payload = (await request.json()) as { body: string; mentions: string[] };
      seenPosts.push(payload);
      if (stubs.post !== undefined) return HttpResponse.json(stubs.post(payload));
      return HttpResponse.json(
        {
          id: "comment-1",
          author: { id: "user-1" },
          at: AT,
          edited: false,
          edited_at: null,
          body: payload.body,
          mentions: payload.mentions,
        },
        { status: 201 },
      );
    }),
    http.patch(
      `/api/v1/resource/${ENTITY}/${DOC}/comments/:commentId`,
      async ({ params, request }) => {
        if (stubs.patchStatus !== undefined) {
          return HttpResponse.json({ title: "nope" }, { status: stubs.patchStatus });
        }
        const payload = (await request.json()) as { body: string };
        return HttpResponse.json({
          id: params["commentId"],
          author: { id: "user-1" },
          at: AT,
          edited: true,
          edited_at: AT,
          body: payload.body,
          mentions: [],
        });
      },
    ),
    http.delete(`/api/v1/resource/${ENTITY}/${DOC}/comments/:commentId`, () => {
      return new HttpResponse(null, { status: stubs.deleteStatus ?? 204 });
    }),
  );
}

function renderPanel(): ReturnType<typeof renderWithProviders> {
  return renderWithProviders(<ActivityPanel entity={ENTITY} documentId={DOC} />);
}

describe("<ActivityPanel>", () => {
  it("shows an empty state when there is no activity", async () => {
    useActivityStubs({ pages: [[]] });
    renderPanel();

    expect(await screen.findByText("No activity yet.", { exact: true })).toBeInTheDocument();
  });

  it("renders every timeline kind", async () => {
    useActivityStubs({
      pages: [
        [
          item({
            id: "t-created",
            kind: "created",
            action: "create",
            actor: { id: "user-2", label: "Ada Lovelace" },
          }),
          item({
            id: "t-updated",
            kind: "updated",
            action: "update",
            actor: { id: null },
            changes: [
              { field: "status", label: "Status", old: "Draft", new: "Paid" },
              { field: "customer_name", label: "Customer name", old: "Acme", new: "Initech" },
            ],
          }),
          item({ id: "t-submitted", kind: "submitted", action: "submit" }),
          item({ id: "t-cancelled", kind: "cancelled", action: "cancel" }),
          item({ id: "t-amended", kind: "amended", action: "amend" }),
          item({ id: "t-deleted", kind: "deleted", action: "delete" }),
          item({ id: "t-system", kind: "system", action: "sudo" }),
          item({
            id: "comment:comment-9",
            kind: "comment",
            action: "create",
            body: "Hello @Ada Lovelace",
            mentions: ["user-2"],
          }),
          item({ id: "comment:comment-10", kind: "comment", action: "delete", deleted: true }),
        ],
      ],
    });
    renderPanel();

    expect(await screen.findByText("created this record")).toBeInTheDocument();
    expect(screen.getByText("updated this record")).toBeInTheDocument();
    expect(screen.getByText("submitted this record")).toBeInTheDocument();
    expect(screen.getByText("cancelled this record")).toBeInTheDocument();
    expect(screen.getByText("amended this record")).toBeInTheDocument();
    expect(screen.getByText("deleted this record")).toBeInTheDocument();
    expect(screen.getByText("system update")).toBeInTheDocument();
    expect(screen.getByText("commented")).toBeInTheDocument();
    // Status-like fields render as old badge to new badge.
    expect(screen.getByText("Draft", { exact: true })).toBeInTheDocument();
    expect(screen.getByText("Paid", { exact: true })).toBeInTheDocument();
    expect(screen.getByText(/Acme/)).toBeInTheDocument();
    expect(screen.getByText(/Initech/)).toBeInTheDocument();
    // Unknown actors never surface raw UUIDs.
    expect(screen.getByText("Someone")).toBeInTheDocument();
    expect(screen.queryByText(/user-2/)).not.toBeInTheDocument();
    // Mentions render in the primary colour with the person's label (the
    // mention span carries the @ prefix, actor names do not).
    const mention = screen.getByText("@Ada Lovelace", { exact: true });
    expect(mention.className).toContain("text-primary");
    expect(screen.getAllByText("Ada Lovelace", { exact: true }).length).toBeGreaterThanOrEqual(2);
    // Deleted comments leave a tombstone.
    expect(screen.getByText("This comment was deleted.", { exact: true })).toBeInTheDocument();
  });

  it("shows an error with a retry button", async () => {
    let calls = 0;
    server.use(
      http.get(`/api/v1/resource/${ENTITY}/${DOC}/timeline`, () => {
        calls += 1;
        if (calls === 1) return HttpResponse.json({ title: "boom" }, { status: 500 });
        return HttpResponse.json({ items: [], next_cursor: null });
      }),
      http.get(`/api/v1/resource/${ENTITY}/${DOC}/mentionable`, () =>
        HttpResponse.json({ items: PEOPLE }),
      ),
    );
    const user = userEvent.setup();
    renderPanel();

    expect(await screen.findByText(/Could not load activity/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("No activity yet.", { exact: true })).toBeInTheDocument();
  });

  it("pages older items behind Load older", async () => {
    useActivityStubs({
      pages: [
        [item({ id: "t-new", kind: "created", action: "create" })],
        [item({ id: "t-old", kind: "submitted", action: "submit" })],
      ],
    });
    const user = userEvent.setup();
    renderPanel();

    expect(await screen.findByText("created this record")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Load older" }));
    expect(await screen.findByText("submitted this record")).toBeInTheDocument();
  });

  it("disables the Comment button while empty and posts a comment", async () => {
    useActivityStubs({ pages: [[]] });
    const user = userEvent.setup();
    renderPanel();

    await screen.findByText("No activity yet.", { exact: true });
    const comment = screen.getByRole("button", { name: "Comment" });
    expect(comment).toBeDisabled();

    await user.type(screen.getByLabelText("Write a comment"), "First!");
    expect(screen.getByRole("button", { name: "Comment" })).toBeEnabled();
    await user.click(screen.getByRole("button", { name: "Comment" }));

    expect(await screen.findByText("commented")).toBeInTheDocument();
    expect(screen.getByLabelText("Write a comment")).toHaveValue("");
    expect(seenPosts).toEqual([{ body: "First!", mentions: [] }]);
  });

  it("shows field errors from the API under the composer", async () => {
    useActivityStubs({
      pages: [[]],
      post: () => {
        throw new Response("unused");
      },
    });
    server.use(
      http.post(`/api/v1/resource/${ENTITY}/${DOC}/comments`, () => {
        return HttpResponse.json(
          { title: "invalid", errors: [{ field: "body", message: "Body is required." }] },
          { status: 400 },
        );
      }),
    );
    const user = userEvent.setup();
    renderPanel();

    await screen.findByText("No activity yet.", { exact: true });
    await user.type(screen.getByLabelText("Write a comment"), "nope");
    await user.click(screen.getByRole("button", { name: "Comment" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Body is required.");
  });

  it("picks a mention with the pointer and sends the user id", async () => {
    useActivityStubs({ pages: [[]] });
    const user = userEvent.setup();
    renderPanel();

    await screen.findByText("No activity yet.", { exact: true });
    await user.type(screen.getByLabelText("Write a comment"), "Hello @Ad");

    await user.click(await screen.findByRole("option", { name: "Ada Lovelace" }));
    expect(screen.getByLabelText("Write a comment")).toHaveValue("Hello @Ada Lovelace ");
    expect(screen.getByText("Mentioning @Ada Lovelace")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Comment" }));
    await waitFor(() => expect(seenPosts).toHaveLength(1));
    expect(seenPosts[0]).toEqual({ body: "Hello @Ada Lovelace", mentions: ["user-2"] });
  });

  it("picks a mention with the keyboard", async () => {
    useActivityStubs({ pages: [[]] });
    const user = userEvent.setup();
    renderPanel();

    await screen.findByText("No activity yet.", { exact: true });
    await user.type(screen.getByLabelText("Write a comment"), "Hi @Al");
    await user.click(screen.getByLabelText("Search people"));
    await user.keyboard("{Enter}");

    await waitFor(() =>
      expect(screen.getByLabelText("Write a comment")).toHaveValue("Hi @Alan Turing "),
    );
  });

  it("edits its own comment inline", async () => {
    useActivityStubs({
      pages: [
        [
          item({
            id: "comment:comment-1",
            kind: "comment",
            action: "create",
            actor: { id: "user-1" },
            body: "Before",
            mentions: [],
          }),
        ],
      ],
    });
    const user = userEvent.setup();
    renderPanel();

    expect(await screen.findByText("Before")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Comment actions" }));
    await user.click(screen.getByRole("menuitem", { name: "Edit" }));

    const editor = screen.getByLabelText("Edit comment");
    await user.clear(editor);
    await user.type(editor, "After");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText("After")).toBeInTheDocument();
    expect(screen.getByText(/\(edited\)/)).toBeInTheDocument();
  });

  it("deletes its own comment behind a confirm into a tombstone", async () => {
    useActivityStubs({
      pages: [
        [
          item({
            id: "comment:comment-1",
            kind: "comment",
            action: "create",
            actor: { id: "user-1" },
            body: "Remove me",
            mentions: [],
          }),
        ],
      ],
    });
    const user = userEvent.setup();
    renderPanel();

    expect(await screen.findByText("Remove me")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Comment actions" }));
    await user.click(screen.getByRole("menuitem", { name: "Delete" }));
    await user.click(screen.getByRole("button", { name: "Delete" }));

    expect(
      await screen.findByText("This comment was deleted.", { exact: true }),
    ).toBeInTheDocument();
    expect(screen.queryByText("Remove me")).not.toBeInTheDocument();
  });

  it("lets a Tenant Admin delete someone else's comment", async () => {
    useActivityStubs({
      pages: [
        [
          item({
            id: "comment:comment-2",
            kind: "comment",
            action: "create",
            actor: { id: "user-2", label: "Ada Lovelace" },
            body: "Theirs",
            mentions: [],
          }),
        ],
      ],
    });
    const user = userEvent.setup();
    renderPanel();

    expect(await screen.findByText("Theirs")).toBeInTheDocument();
    // The shared renderer signs in without roles; grant the admin role
    // after mount (the store update re-renders the row).
    useSessionStore.getState().setSession({
      tenantId: "tenant-1",
      userId: "user-1",
      email: "test@example.com",
      accessToken: "test-token",
      roles: ["Tenant Admin"],
    });
    await user.click(await screen.findByRole("button", { name: "Comment actions" }));
    expect(screen.queryByRole("menuitem", { name: "Edit" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("menuitem", { name: "Delete" }));
    await user.click(screen.getByRole("button", { name: "Delete" }));

    expect(
      await screen.findByText("This comment was deleted.", { exact: true }),
    ).toBeInTheDocument();
  });

  it("shows a relative time with the absolute time on hover", async () => {
    useActivityStubs({
      pages: [[item({ id: "t-created", kind: "created", action: "create" })]],
    });
    renderPanel();

    const time = await screen.findByText(/\d+ min ago|just now|\d+ hr ago/);
    expect(time.tagName).toBe("TIME");
    expect(time).toHaveAttribute("title");
    expect(time.getAttribute("title")).not.toBe(time.textContent);
  });
});

describe("activity panel helpers", () => {
  it("formats relative times without raw timestamps", () => {
    const now = new Date("2026-10-31T12:00:00.000Z").getTime();
    expect(formatRelativeTime("2026-10-31T11:59:30.000Z", now)).toBe("just now");
    expect(formatRelativeTime("2026-10-31T11:58:00.000Z", now)).toBe("2 min ago");
    expect(formatRelativeTime("2026-10-31T10:00:00.000Z", now)).toBe("2 hr ago");
    expect(formatRelativeTime("not-a-date", now)).toBe("not-a-date");
  });

  it("renders primitive and missing change values as text", () => {
    expect(formatChangeValue(null)).toBe("empty");
    expect(formatChangeValue("Paid")).toBe("Paid");
    expect(formatChangeValue(3)).toBe("3");
  });

  it("splits comment bodies on mention labels only", () => {
    const segments = renderCommentSegments("Hi @Ada Lovelace!", PEOPLE);
    expect(segments).toEqual([
      { text: "Hi ", mention: false },
      { text: "Ada Lovelace", mention: true },
      { text: "!", mention: false },
    ]);
    expect(renderCommentSegments("No mentions", PEOPLE)).toEqual([
      { text: "No mentions", mention: false },
    ]);
  });

  it("detects the @ query before the caret and prunes stale mentions", () => {
    expect(mentionQueryBeforeCursor("Hello @Ad", 9)).toBe("Ad");
    expect(mentionQueryBeforeCursor("Hello @Ad", 5)).toBeNull();
    expect(mentionQueryBeforeCursor("no at here", 11)).toBeNull();
    const mentions = [
      { id: "user-2", label: "Ada Lovelace" },
      { id: "user-3", label: "Alan Turing" },
    ];
    expect(pruneMentions("Hi @Ada Lovelace", mentions)).toEqual([mentions[0]]);
    expect(applyMentionPick("Hi @Ad", 6, "Ada Lovelace").value).toBe("Hi @Ada Lovelace ");
  });

  it("persists collapse state per user and survives storage failures", () => {
    expect(readActivityOpen("user-1")).toBe(true);
    writeActivityOpen("user-1", false);
    expect(readActivityOpen("user-1")).toBe(false);
    writeActivityOpen("user-1", true);
    expect(readActivityOpen("user-1")).toBe(true);

    const store = window.localStorage;
    const throwing = {
      getItem: (): string => {
        throw new Error("denied");
      },
      setItem: (): void => {
        throw new Error("denied");
      },
    };
    Object.defineProperty(window, "localStorage", { value: throwing, configurable: true });
    try {
      expect(readActivityOpen("user-1")).toBe(true);
      expect(() => writeActivityOpen("user-1", false)).not.toThrow();
    } finally {
      Object.defineProperty(window, "localStorage", { value: store });
    }
  });

  it("remembers collapse across mounts", async () => {
    const { unmount } = renderWithProviders(<ActivityPanel entity={ENTITY} documentId={DOC} />);
    expect(readActivityOpen("user-1")).toBe(true);
    writeActivityOpen("user-1", false);
    unmount();
    expect(readActivityOpen("user-1")).toBe(false);
    writeActivityOpen("user-1", true);
    void within;
  });
});
