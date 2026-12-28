import {
  formatMessage,
  useSessionStore,
  type CommentItem,
  type FieldDef,
  type MentionableItem,
  type TimelineItem,
  useUiStore,
} from "@justerp/engine";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import { actorDisplayName, authorDisplayName, isTimelineItem } from "../engine/activity.js";
import { fakeBackend } from "../test/msw/handlers.js";
import { server } from "../test/msw/server.js";
import { ITEM, itemMeta, itemRecords } from "../test/orderFixtures.js";
import { renderWithProviders, testI18nMessages } from "../test/render.js";
import {
  ActivityPanel,
  applyMentionPick,
  findMentionTrigger,
  formatChangeValue,
  formatRelativeTime,
  pruneMentions,
  readActivityOpen,
  renderCommentSegments,
  writeActivityOpen,
} from "./ActivityPanel.js";

const ENTITY = "test.Customer";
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
  };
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
          author: { id: "user-1", label: "Test User" },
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
          id: params.commentId,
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

function renderPanel(language = "en"): ReturnType<typeof renderWithProviders> {
  return renderWithProviders(<ActivityPanel entity={ENTITY} documentId={DOC} />, { language });
}

describe("<ActivityPanel>", () => {
  it("shows an empty state when there is no activity", async () => {
    useActivityStubs({ pages: [[]] });
    renderPanel();

    expect(await screen.findByText("No activity yet.", { exact: true })).toBeInTheDocument();
  });

  it("drops malformed rows instead of crashing the feed", async () => {
    // A catch-all mock answering the timeline route with a document list
    // (rows without kind/actor/at, as responsive-layout.spec.ts did before
    // activity-stubs.ts): the malformed row never renders and the page
    // keeps working instead of unmounting the form.
    const garbage = {
      id: "rec-1",
      name: "CUST-00001",
      customer_name: "Acme",
      version: 2,
    } as unknown as TimelineItem;
    useActivityStubs({ pages: [[garbage]] });
    renderPanel();
    expect(await screen.findByText("No activity yet.")).toBeInTheDocument();
    expect(screen.queryByText("CUST-00001")).not.toBeInTheDocument();
  });

  it("keeps well-formed rows next to malformed ones", async () => {
    const garbage = { id: "rec-1", name: "CUST-00001" } as unknown as TimelineItem;
    useActivityStubs({
      pages: [[garbage, item({ id: "ok-1", kind: "created" })]],
    });
    renderPanel();
    expect(await screen.findByText("created this record")).toBeInTheDocument();
    expect(screen.queryByText("No activity yet.")).not.toBeInTheDocument();
  });

  it("names an unknown person and the fields of every record in the reader's language", async () => {
    const changes = [
      { field: "name", label: "Name", old: null, new: "SO-1" },
      { field: "workflow_state", label: "State", old: null, new: "Draft" },
    ];
    const created = item({ id: "new", kind: "created", action: "insert", changes });
    useActivityStubs({ pages: [[{ ...created, actor: { id: null } }]] });
    renderPanel("hu");
    expect(await screen.findByText("Valaki")).toBeInTheDocument();
    expect(screen.getByText("Név:")).toBeInTheDocument();
    expect(screen.getByText("Állapot:")).toBeInTheDocument();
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

  describe("when the answer to a comment gets lost", () => {
    interface Stored {
      id: string;
      body: string;
      sent: string;
      deleted: boolean;
    }

    /** Keeps comments by their key, as the API does, and loses the first answer. */
    function useLossyComments(): Map<string | null, Stored> {
      useActivityStubs();
      const stored = new Map<string | null, Stored>();
      const comment = ({ id, body }: Stored) => ({
        id,
        author: { id: "user-1" },
        at: AT,
        edited: false,
        edited_at: null,
        body,
        mentions: [],
      });
      server.use(
        http.get(`/api/v1/resource/${ENTITY}/${DOC}/timeline`, () => {
          const items = [...stored.values()]
            .filter((one) => !one.deleted)
            .map((one) => ({ ...comment(one), id: `comment:${one.id}`, kind: "comment" }))
            .map(({ author, ...one }) => ({ ...one, actor: author, action: "create" }));
          return HttpResponse.json({ items: items.reverse(), next_cursor: null });
        }),
        http.post(`/api/v1/resource/${ENTITY}/${DOC}/comments`, async ({ request }) => {
          const key = request.headers.get("Idempotency-Key");
          const sent = await request.text();
          const { body } = JSON.parse(sent) as { body: string };
          const before = stored.get(key);
          if (before !== undefined && before.sent !== sent) {
            const errors = [{ field: "Idempotency-Key", message: "used" }];
            return HttpResponse.json({ title: "used", errors }, { status: 422 });
          }
          const one = before ?? { id: `c-${stored.size + 1}`, body, sent, deleted: false };
          stored.set(key, one);
          const isFirst = before === undefined && stored.size === 1;
          return isFirst ? HttpResponse.error() : HttpResponse.json(comment(one));
        }),
      );
      return stored;
    }

    const bodies = (stored: Map<string | null, Stored>) =>
      [...stored.values()].map((comment) => comment.body);

    it("posts it once, and one written since as another", async () => {
      const stored = useLossyComments();
      const user = userEvent.setup();
      renderPanel();
      const box = await screen.findByRole("textbox", { name: "Write a comment" });
      await user.type(box, "Call");
      await user.click(screen.getByRole("button", { name: "Comment" }));
      await waitFor(() => expect(screen.getByRole("button", { name: "Comment" })).toBeEnabled());
      expect(box).toHaveValue("Call");
      // Nobody knows whether it was posted, so it isn't called failed.
      const [toast] = useUiStore.getState().toasts;
      expect(toast?.title).toMatch(/not known whether this went through/);
      await user.type(box, " back");
      await user.click(screen.getByRole("button", { name: "Comment" }));
      await waitFor(() => expect(box).toHaveValue(""));
      // What everybody can read already is not rewritten.
      expect(bodies(stored)).toEqual(["Call", "Call back"]);
      expect(await screen.findByText("Call")).toBeInTheDocument();
      expect(screen.getByText("Call back")).toBeInTheDocument();
      await user.type(box, "Done");
      await user.click(screen.getByRole("button", { name: "Comment" }));
      await waitFor(() => expect(box).toHaveValue(""));
      expect(bodies(stored)).toEqual(["Call", "Call back", "Done"]);
    });

    it.each(["Call", "Call back"])(
      "does not bring it back once it is deleted (then posting %j)",
      async (next) => {
        const stored = useLossyComments();
        const user = userEvent.setup();
        renderPanel();
        const box = await screen.findByRole("textbox", { name: "Write a comment" });
        await user.type(box, "Call");
        await user.click(screen.getByRole("button", { name: "Comment" }));
        await waitFor(() => expect(screen.getByRole("button", { name: "Comment" })).toBeEnabled());
        for (const comment of stored.values()) comment.deleted = true;
        await user.clear(box);
        await user.type(box, next);
        await user.click(screen.getByRole("button", { name: "Comment" }));
        await waitFor(() => expect(box).toHaveValue(""));
        await waitFor(() => expect(screen.queryByText("Call")).not.toBeInTheDocument());
        expect(screen.queryAllByText("Call back")).toHaveLength(next === "Call" ? 0 : 1);
      },
    );
  });

  it.each([
    ["the same text", "", ["Call"]],
    ["another text", " back", ["Call", "Call back"]],
  ])(
    "posts a comment once when its answer is no longer kept, and then %s",
    async (_name, more, expected) => {
      useActivityStubs();
      const posted: string[] = [];
      const keys: (string | null)[] = [];
      server.use(
        http.post(`/api/v1/resource/${ENTITY}/${DOC}/comments`, async ({ request }) => {
          const key = request.headers.get("Idempotency-Key");
          if (keys.includes(key)) {
            const details = { records: [{ entity: ENTITY, id: DOC }] };
            return HttpResponse.json({ title: "Already done", details }, { status: 410 });
          }
          keys.push(key);
          const { body } = (await request.json()) as { body: string };
          posted.push(body);
          if (posted.length === 1) return HttpResponse.error();
          const times = { at: AT, edited: false, edited_at: null };
          const author = { id: "user-1" };
          return HttpResponse.json({ id: "c-2", author, ...times, body, mentions: [] });
        }),
      );
      const user = userEvent.setup();
      renderPanel();
      const box = await screen.findByRole("textbox", { name: "Write a comment" });
      await user.type(box, "Call");
      await user.click(screen.getByRole("button", { name: "Comment" }));
      await waitFor(() => expect(screen.getByRole("button", { name: "Comment" })).toBeEnabled());
      if (more !== "") await user.type(box, more);
      await user.click(screen.getByRole("button", { name: "Comment" }));
      await waitFor(() => expect(box).toHaveValue(""));
      expect(posted).toEqual(expected);
    },
  );

  it("keeps what is typed while a comment is on its way", async () => {
    useActivityStubs();
    const user = userEvent.setup();
    renderPanel();
    const box = await screen.findByRole("textbox", { name: "Write a comment" });
    await user.type(box, "One");
    fireEvent.click(screen.getByRole("button", { name: "Comment" }));
    fireEvent.change(box, { target: { value: "One, two" } });
    await waitFor(() => expect(seenPosts).toHaveLength(1));
    await waitFor(() => expect(screen.getByRole("button", { name: "Comment" })).toBeEnabled());
    expect(box).toHaveValue("One, two");
  });

  it("shows field errors from the API under the composer", async () => {
    useActivityStubs({
      pages: [[]],
      post: () => {
        // eslint-disable-next-line @typescript-eslint/only-throw-error -- MSW resolvers throw a Response to short-circuit a handler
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

  it("drives the mention list from the textarea with ArrowDown and Enter", async () => {
    useActivityStubs({ pages: [[]] });
    const user = userEvent.setup();
    renderPanel();

    await screen.findByText("No activity yet.", { exact: true });
    const area = screen.getByLabelText("Write a comment");
    await user.type(area, "Hi @a");

    // Both people match; the highlight starts on the first one.
    await screen.findByRole("option", { name: "Ada Lovelace" });
    expect(area).toHaveAttribute("aria-activedescendant", "mention-option-user-2");

    await user.keyboard("{ArrowDown}");
    expect(area).toHaveAttribute("aria-activedescendant", "mention-option-user-3");
    // The list owns the key: no newline lands in the textarea.
    expect(area).toHaveValue("Hi @a");

    await user.keyboard("{Enter}");
    await waitFor(() => expect(area).toHaveValue("Hi @Alan Turing "));
    expect(screen.queryByRole("option")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Comment" }));
    await waitFor(() => expect(seenPosts).toHaveLength(1));
    expect(seenPosts[0]).toEqual({ body: "Hi @Alan Turing", mentions: ["user-3"] });
  });

  it("selects with Tab, wraps with ArrowUp, and closes with Escape", async () => {
    useActivityStubs({ pages: [[]] });
    const user = userEvent.setup();
    renderPanel();

    await screen.findByText("No activity yet.", { exact: true });
    const area = screen.getByLabelText("Write a comment");
    await user.type(area, "Hi @a");
    await screen.findByRole("option", { name: "Ada Lovelace" });

    // ArrowUp from the first candidate wraps to the last one.
    await user.keyboard("{ArrowUp}");
    expect(area).toHaveAttribute("aria-activedescendant", "mention-option-user-3");
    await user.keyboard("{Tab}");
    await waitFor(() => expect(area).toHaveValue("Hi @Alan Turing "));

    // Escape closes the list and leaves the text alone. Type at the end
    // of the draft: user.type clicks first, which moves the caret, so
    // focus, pin the caret, then send keys without another click.
    area.focus();
    const field = area as HTMLTextAreaElement;
    field.setSelectionRange(field.value.length, field.value.length);
    await user.keyboard("@a");
    await screen.findByRole("option", { name: "Ada Lovelace" });
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("option")).not.toBeInTheDocument());
    expect(area).toHaveValue("Hi @Alan Turing @a");
  });

  it("never opens the picker for email-like text", async () => {
    useActivityStubs({ pages: [[]] });
    const user = userEvent.setup();
    renderPanel();

    await screen.findByText("No activity yet.", { exact: true });
    await user.type(screen.getByLabelText("Write a comment"), "mail a@b");
    expect(screen.queryByRole("option")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Write a comment")).toHaveValue("mail a@b");
  });

  it("inserts email-style labels exactly once", async () => {
    const person = { id: "user-9", label: "demo-admin@justerp.test" };
    useActivityStubs({ pages: [[]], people: [person] });
    const user = userEvent.setup();
    renderPanel();

    await screen.findByText("No activity yet.", { exact: true });
    await user.type(screen.getByLabelText("Write a comment"), "Hey ... cc @dem");
    await user.click(await screen.findByRole("option", { name: person.label }));
    expect(screen.getByLabelText("Write a comment")).toHaveValue(
      "Hey ... cc @demo-admin@justerp.test ",
    );

    await user.click(screen.getByRole("button", { name: "Comment" }));
    await waitFor(() => expect(seenPosts).toHaveLength(1));
    expect(seenPosts[0]).toEqual({
      body: "Hey ... cc @demo-admin@justerp.test",
      mentions: ["user-9"],
    });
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
      pages: [
        [
          item({
            id: "t-created",
            kind: "created",
            action: "create",
            at: new Date(Date.now() - 2 * 60_000).toISOString(),
          }),
        ],
      ],
    });
    renderPanel();

    const time = await screen.findByText(/\d+ min ago|just now/);
    expect(time.tagName).toBe("TIME");
    expect(time).toHaveAttribute("title");
    expect(time.getAttribute("title")).not.toBe(time.textContent);
  });
});

describe("changed values", () => {
  const fields: FieldDef[] = [
    { name: "total", type: "currency", label: "Total" },
    {
      name: "base_total",
      type: "currency",
      label: "Base total",
      options: { currency_field: "base_currency" },
    },
    {
      name: "lines",
      type: "table",
      label: "Lines",
      options: {
        fields: [
          { name: "item", type: "link", label: "Item", target: ITEM },
          {
            name: "unit",
            type: "select",
            label: "Unit",
            options: { choices: [{ value: "pcs", label: "Pieces" }] },
          },
        ],
      },
    },
  ];
  const lineChange = (id: string, kind: string, action: string, field: string, value: unknown) =>
    item({
      id,
      kind: kind as TimelineItem["kind"],
      action,
      child: { entity: "test.OrderLine", field: "lines", id },
      changes: [{ field, label: field, old: null, new: value }],
    });

  it("reads like the form: labels, titles, choices and formatted amounts", async () => {
    server.use(...fakeBackend(ITEM, { meta: itemMeta, records: itemRecords }));
    useActivityStubs({
      pages: [
        [
          item({
            id: "t-1",
            kind: "updated",
            action: "update",
            changes: [
              { field: "total", label: "total", old: null, new: "1234.5" },
              { field: "base_total", label: "base_total", old: null, new: "9" },
            ],
          }),
          lineChange("l-1", "created", "insert", "item", "item-bolt"),
          lineChange("l-2", "updated", "update", "unit", "pcs"),
          lineChange("l-3", "updated", "update", "item", "item-secret"),
        ],
      ],
    });
    renderWithProviders(
      <ActivityPanel
        entity={ENTITY}
        documentId={DOC}
        fields={fields}
        doc={{ currency_code: "USD", base_currency: "HUF" }}
      />,
    );

    expect(await screen.findByText("$1,234.50")).toBeInTheDocument();
    expect(screen.getByText(/^HUF\s9/)).toBeInTheDocument();
    expect(screen.getByText("added a row to Lines")).toBeInTheDocument();
    expect(screen.getAllByText("changed a row in Lines")).toHaveLength(2);
    expect(await screen.findByText("Bolt M8")).toBeInTheDocument();
    expect(screen.getByText("Pieces")).toBeInTheDocument();
    expect(await screen.findByText("Not available")).toBeInTheDocument();
    expect(document.body).not.toHaveTextContent("item-");
  });

  it("shows a new record's values without an empty before", async () => {
    server.use(...fakeBackend(ITEM, { meta: itemMeta, records: itemRecords }));
    useActivityStubs({ pages: [[lineChange("l-1", "created", "insert", "unit", "pcs")]] });
    renderWithProviders(<ActivityPanel entity={ENTITY} documentId={DOC} fields={fields} />);
    const change = (await screen.findByText("Pieces")).closest("li");
    expect(change).toHaveTextContent(/^Unit: Pieces$/);
  });

  it("shows a deleted record's values without an empty after", async () => {
    server.use(...fakeBackend(ITEM, { meta: itemMeta, records: itemRecords }));
    const removed = lineChange("l-1", "deleted", "delete", "unit", null);
    removed.changes = [{ field: "unit", label: "unit", old: "pcs", new: null }];
    useActivityStubs({ pages: [[removed]] });
    renderWithProviders(<ActivityPanel entity={ENTITY} documentId={DOC} fields={fields} />);
    const change = (await screen.findByText("Pieces")).closest("li");
    expect(change).toHaveTextContent(/^Unit: Pieces$/);
  });
});

describe("activity panel helpers", () => {
  it("formats relative times without raw timestamps", () => {
    const now = new Date("2026-10-31T12:00:00.000Z").getTime();
    const t = (key: string, params?: Record<string, unknown>): string =>
      formatMessage(testI18nMessages()[key] ?? key, "en", params);
    const format = (at: string): string => formatRelativeTime(at, { t, language: "en" }, now);
    expect(format("2026-10-31T11:59:30.000Z")).toBe("just now");
    expect(format("2026-10-31T11:58:00.000Z")).toBe("2 min ago");
    expect(format("2026-10-31T10:00:00.000Z")).toBe("2 hr ago");
    expect(format("2026-10-28T10:00:00.000Z")).toBe("3 days ago");
    expect(format("not-a-date")).toBe("not-a-date");
  });

  it("renders primitive and missing change values as text", () => {
    expect(formatChangeValue(null, "empty")).toBe("empty");
    expect(formatChangeValue("Paid", "empty")).toBe("Paid");
    expect(formatChangeValue(3, "empty")).toBe("3");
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

  it("highlights only the stored mention ids in the feed", () => {
    const body = "Hi @Ada Lovelace and @Alan Turing";
    expect(renderCommentSegments(body, PEOPLE, ["user-2"])).toEqual([
      { text: "Hi ", mention: false },
      { text: "Ada Lovelace", mention: true },
      { text: " and @Alan Turing", mention: false },
    ]);
    // Unknown ids highlight nothing but keep the text intact.
    expect(renderCommentSegments(body, PEOPLE, ["user-9"])).toEqual([
      { text: body, mention: false },
    ]);
  });

  it("finds the trigger @ and replaces exactly the query", () => {
    expect(findMentionTrigger("Hello @Ad", 9)).toEqual({ index: 6, query: "Ad" });
    expect(findMentionTrigger("Hello @Ad", 5)).toBeNull();
    expect(findMentionTrigger("no at here", 11)).toBeNull();
    // An @ preceded by a letter or digit (e-mail) is not a trigger.
    expect(findMentionTrigger("mail a@b", 8)).toBeNull();
    expect(findMentionTrigger("(@x", 3)).toEqual({ index: 1, query: "x" });
    // A trailing space closes the query.
    expect(findMentionTrigger("Hey @dem ", 9)).toBeNull();
    // Bare @ opens the picker with an empty query.
    expect(findMentionTrigger("Hi @", 4)).toEqual({ index: 3, query: "" });
    const picked = applyMentionPick("Hi @Ad", 3, 6, "Ada Lovelace");
    expect(picked).toEqual({ value: "Hi @Ada Lovelace ", cursor: 17 });
  });

  it("replaces email-style labels without duplication", () => {
    const label = "demo-admin@justerp.test";
    const picked = applyMentionPick("Hey ... cc @dem", 11, 15, label);
    expect(picked.value).toBe("Hey ... cc @demo-admin@justerp.test ");
    expect(picked.cursor).toBe(11 + label.length + 2);
  });

  it("drops the mention id when its text is deleted before sending", async () => {
    const person = { id: "user-9", label: "demo-admin@justerp.test" };
    useActivityStubs({ pages: [[]], people: [person] });
    const user = userEvent.setup();
    renderPanel();

    await screen.findByText("No activity yet.", { exact: true });
    const area = screen.getByLabelText("Write a comment");
    await user.type(area, "Hey @dem");
    await user.click(await screen.findByRole("option", { name: person.label }));
    expect(area).toHaveValue("Hey @demo-admin@justerp.test ");

    // Deleting the label text drops the recorded id, so the POST sends
    // no mentions even though one was picked earlier.
    await user.clear(area);
    await user.type(area, "Hey there");
    await user.click(screen.getByRole("button", { name: "Comment" }));
    await waitFor(() => expect(seenPosts).toHaveLength(1));
    expect(seenPosts[0]).toEqual({ body: "Hey there", mentions: [] });
  });

  it("accepts only well-formed timeline items", () => {
    expect(isTimelineItem(item({ id: "a", kind: "created" }))).toBe(true);
    // A document row from a catch-all mock: no kind, no actor, no at.
    expect(isTimelineItem({ id: "rec-1", customer_name: "Acme" })).toBe(false);
    expect(
      isTimelineItem({
        ...item({ id: "b", kind: "created" }),
        actor: undefined,
      }),
    ).toBe(false);
    expect(isTimelineItem({ ...item({ id: "c", kind: "created" }), kind: "renamed" })).toBe(false);
    expect(isTimelineItem({ ...item({ id: "d", kind: "created" }), at: null })).toBe(false);
    expect(isTimelineItem(null)).toBe(false);
    expect(isTimelineItem("created")).toBe(false);
  });

  it("resolves display names without throwing on missing actors", () => {
    const noActor = { actor: undefined } as unknown as Pick<TimelineItem, "actor">;
    expect(actorDisplayName(noActor, PEOPLE, "Someone")).toBe("Someone");
    const noAuthor = { author: null, mentions: [] } as unknown as Pick<
      CommentItem,
      "author" | "mentions"
    >;
    expect(authorDisplayName(noAuthor, PEOPLE, "Someone")).toBe("Someone");
  });

  it("resolves actor and author labels without raw UUIDs", () => {
    // Server-resolved labels win over the mentionable list.
    expect(
      actorDisplayName({ actor: { id: "user-2", label: "Ada Admin" } }, PEOPLE, "Someone"),
    ).toBe("Ada Admin");
    // Optimistic items without a label fall back to the mentionable list.
    expect(actorDisplayName({ actor: { id: "user-2" } }, PEOPLE, "Someone")).toBe("Ada Lovelace");
    // Unknown actors never surface raw UUIDs.
    expect(actorDisplayName({ actor: { id: "user-9" } }, PEOPLE, "Someone")).toBe("Someone");
    expect(actorDisplayName({ actor: { id: null } }, PEOPLE, "Someone")).toBe("Someone");
    // Comment authors follow the same rule.
    expect(
      authorDisplayName(
        { author: { id: "user-2", label: "Ada Admin" }, mentions: [] },
        PEOPLE,
        "Someone",
      ),
    ).toBe("Ada Admin");
    expect(authorDisplayName({ author: { id: "user-2" }, mentions: [] }, PEOPLE, "Someone")).toBe(
      "Ada Lovelace",
    );
    expect(authorDisplayName({ author: { id: null }, mentions: [] }, PEOPLE, "Someone")).toBe(
      "Someone",
    );
  });

  it("prunes mentions whose text was edited away", () => {
    const mentions = [
      { id: "user-2", label: "Ada Lovelace" },
      { id: "user-3", label: "Alan Turing" },
    ];
    expect(pruneMentions("Hi @Ada Lovelace", mentions)).toEqual([mentions[0]]);
    // Deleting the label text drops the id so it is never sent.
    expect(pruneMentions("Hi Ada", mentions)).toEqual([]);
    expect(pruneMentions("Hi @Ada", mentions)).toEqual([]);
  });

  it("labels the signed-in user's own items as You", async () => {
    useActivityStubs({
      pages: [
        [
          item({
            id: "comment:comment-7",
            kind: "comment",
            action: "create",
            actor: { id: "user-1", label: "Test User" },
            body: "Mine",
            mentions: [],
          }),
        ],
      ],
    });
    renderPanel();

    const you = await screen.findByText("You", { exact: true });
    expect(you).toHaveAttribute("title", "Test User");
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
  });
});
