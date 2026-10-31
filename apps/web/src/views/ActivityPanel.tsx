import { useMemo, useRef, useState, type JSX } from "react";
import type { KeyboardEvent as ReactKeyboardEvent } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { getApi } from "../app/api.js";
import {
  ApiError,
  activityKeys,
  useIsTenantAdmin,
  useSessionStore,
  useUiStore,
  type CommentItem,
  type MentionableItem,
  type TimelineItem,
} from "@justerp/engine";
import {
  Button,
  Command,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
  ConfirmDialog,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
  Icon,
  Popover,
  PopoverAnchor,
  PopoverContent,
  Skeleton,
  StatusBadge,
  Textarea,
} from "@justerp/ui";
import {
  actorDisplayName,
  composerFieldError,
  removeTimelineComment,
  useCreateComment,
  useMentionable,
  useTimeline,
  tombstoneTimelineComment,
  type MentionSelection,
  type TimelineCache,
} from "../engine/activity.js";

/** localStorage key for the panel collapse state, one per user (issue 168). */
export function activityPanelStorageKey(userId: string | null): string {
  return `justerp:activity-open:${userId ?? "anonymous"}`;
}

/** Read the persisted collapse state; the page works without storage. */
export function readActivityOpen(userId: string | null): boolean {
  try {
    const raw = window.localStorage.getItem(activityPanelStorageKey(userId));
    if (raw === "0") return false;
    if (raw === "1") return true;
  } catch {
    // Storage unavailable (private mode, disabled cookies): default open.
  }
  return true;
}

/** Persist the collapse state; failures stay silent by design. */
export function writeActivityOpen(userId: string | null, open: boolean): void {
  try {
    window.localStorage.setItem(activityPanelStorageKey(userId), open ? "1" : "0");
  } catch {
    // The page must work without localStorage.
  }
}

export interface ActivityPanelProps {
  entity: string;
  documentId: string;
}

/**
 * Document activity: a comment composer plus the merged timeline feed
 * (`ARCHITECTURE.md` §19, §20). Beside the form on wide screens, a
 * section below it on narrow ones — the parent controls placement.
 */
export function ActivityPanel({ entity, documentId }: ActivityPanelProps): JSX.Element {
  const timeline = useTimeline(entity, documentId);
  const mentionable = useMentionable(entity, documentId, "");
  const queryClient = useQueryClient();
  const pushToast = useUiStore((state) => state.pushToast);
  const patch = usePatchComment(entity, documentId);
  const remove = useDeleteComment(entity, documentId);
  const people = useMemo(() => mentionable.data?.items ?? [], [mentionable.data]);
  const items = useMemo(
    () => timeline.data?.pages.flatMap((page) => page.items) ?? [],
    [timeline.data],
  );
  const feedKey = activityKeys.timeline(entity, documentId);

  async function saveEdit(
    timelineId: string,
    commentId: string,
    body: string,
  ): Promise<CommentItem> {
    const saved = await patch.mutateAsync({ commentId, body });
    queryClient.setQueryData<TimelineCache | undefined>(feedKey, (previous) =>
      previous === undefined
        ? previous
        : {
            ...previous,
            pages: previous.pages.map((page) => ({
              ...page,
              items: page.items.map((entry) =>
                entry.id === timelineId
                  ? { ...entry, body: saved.body, edited: saved.edited, edited_at: saved.edited_at }
                  : entry,
              ),
            })),
          },
    );
    return saved;
  }

  async function removeComment(timelineId: string, commentId: string): Promise<void> {
    try {
      await remove.mutateAsync(commentId);
    } catch (caught) {
      pushToast({
        title: "Could not delete the comment.",
        variant: "error",
        description: caught instanceof Error ? caught.message : undefined,
      });
      throw caught;
    }
    void timelineId;
  }

  return (
    <div className="flex flex-col gap-4">
      <CommentComposer entity={entity} documentId={documentId} />
      {timeline.isPending ? (
        <div role="status" aria-label="Loading activity" className="flex flex-col gap-3">
          <span className="sr-only">Loading activity…</span>
          <Skeleton className="h-12 w-full" />
          <Skeleton className="h-12 w-full" />
          <Skeleton className="h-12 w-11/12" />
        </div>
      ) : timeline.isError ? (
        <div role="alert" className="flex flex-col gap-2">
          <p className="text-sm text-muted-foreground">
            Could not load activity. {timeline.error instanceof Error ? timeline.error.message : ""}
          </p>
          <Button type="button" variant="outline" size="sm" onClick={() => void timeline.refetch()}>
            Retry
          </Button>
        </div>
      ) : items.length === 0 ? (
        <p role="status" className="text-sm text-muted-foreground">
          No activity yet.
        </p>
      ) : (
        <>
          <ol className="relative flex flex-col gap-4 border-l border-border pl-0">
            {items.map((item) => (
              <TimelineRow
                key={item.id}
                item={item}
                people={people}
                onSaveEdit={saveEdit}
                onDelete={removeComment}
              />
            ))}
          </ol>
          {timeline.hasNextPage && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={timeline.isFetchingNextPage}
              onClick={() => void timeline.fetchNextPage()}
            >
              {timeline.isFetchingNextPage ? "Loading…" : "Load older"}
            </Button>
          )}
        </>
      )}
    </div>
  );
}

/** Relative age ("2 min ago") with the absolute time on hover (issue 168). */
export function formatRelativeTime(at: string, now: number = Date.now()): string {
  const then = new Date(at).getTime();
  if (Number.isNaN(then)) return at;
  const seconds = Math.max(0, Math.floor((now - then) / 1000));
  if (seconds < 60) return "just now";
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} hr ago`;
  const days = Math.floor(hours / 24);
  if (days < 30) return `${days} day${days === 1 ? "" : "s"} ago`;
  return new Date(at).toLocaleDateString();
}

/** Absolute timestamp for the `title` tooltip. */
export function formatAbsoluteTime(at: string): string {
  const date = new Date(at);
  if (Number.isNaN(date.getTime())) return at;
  return date.toLocaleString();
}

const KIND_ICON: Record<TimelineItem["kind"], string> = {
  created: "CirclePlus",
  updated: "Pencil",
  submitted: "Send",
  cancelled: "CircleX",
  amended: "History",
  deleted: "Trash2",
  system: "Shield",
  comment: "MessageSquare",
};

interface RowCallbacks {
  onSaveEdit: (timelineId: string, commentId: string, body: string) => Promise<CommentItem>;
  onDelete: (timelineId: string, commentId: string) => Promise<void>;
}

function TimelineRow({
  item,
  people,
  onSaveEdit,
  onDelete,
}: { item: TimelineItem; people: MentionableItem[] } & RowCallbacks): JSX.Element {
  const name = actorDisplayName(item);
  const when = formatRelativeTime(item.at);
  const absolute = formatAbsoluteTime(item.at);
  return (
    <li className="relative flex gap-3 pl-4">
      <span
        aria-hidden="true"
        className="absolute top-0.5 -left-[9px] flex size-4 items-center justify-center rounded-full border border-border bg-card text-muted-foreground"
      >
        <Icon name={KIND_ICON[item.kind]} className="size-2.5" />
      </span>
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        <p className="text-sm">
          <span className="font-medium">{name}</span>{" "}
          <span className="text-muted-foreground">{headlineFor(item)}</span>{" "}
          <time dateTime={item.at} title={absolute} className="text-xs text-muted-foreground">
            {when}
          </time>
        </p>
        <ItemBody item={item} people={people} onSaveEdit={onSaveEdit} onDelete={onDelete} />
      </div>
    </li>
  );
}

/** One-line summary per timeline kind. */
function headlineFor(item: TimelineItem): string {
  switch (item.kind) {
    case "comment":
      return item.deleted === true ? "deleted a comment" : "commented";
    case "created":
      return "created this record";
    case "submitted":
      return "submitted this record";
    case "cancelled":
      return "cancelled this record";
    case "amended":
      return "amended this record";
    case "deleted":
      return "deleted this record";
    case "system":
      return "system update";
    case "updated":
      return "updated this record";
  }
}

/** Plain-text value rendering; never a raw object dump. */
export function formatChangeValue(value: unknown): string {
  if (value === null || value === undefined || value === "") return "empty";
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  return JSON.stringify(value);
}

/** Status-like fields render as badges; everything else as plain text. */
function isStatusField(field: string, label: string): boolean {
  return field.toLowerCase() === "status" || label.toLowerCase().includes("status");
}

function ItemBody({
  item,
  people,
  onSaveEdit,
  onDelete,
}: { item: TimelineItem; people: MentionableItem[] } & RowCallbacks): JSX.Element | null {
  if (item.kind === "comment") {
    if (item.deleted === true || item.body === undefined) {
      return <CommentTombstone item={item} />;
    }
    return <CommentBody item={item} people={people} onSaveEdit={onSaveEdit} onDelete={onDelete} />;
  }
  const changes = item.changes ?? [];
  if (changes.length === 0) return null;
  return (
    <ul className="flex flex-col gap-1">
      {changes.map((change, index) => (
        // Field names are unique per change entry; the index only breaks
        // ties for child-table rows that touch the same field twice.
        // eslint-disable-next-line react/no-array-index-key
        <li key={`${change.field}:${index}`} className="text-sm">
          <span className="text-muted-foreground">{change.label}: </span>
          {isStatusField(change.field, change.label) ? (
            <span className="inline-flex flex-wrap items-center gap-1">
              <StatusBadge tone="neutral">{formatChangeValue(change.old)}</StatusBadge>
              <span aria-hidden="true" className="text-muted-foreground">
                →
              </span>
              <StatusBadge tone="info">{formatChangeValue(change.new)}</StatusBadge>
            </span>
          ) : (
            <span>
              <span className="text-muted-foreground">{formatChangeValue(change.old)}</span>{" "}
              <span aria-hidden="true" className="text-muted-foreground">
                →{" "}
              </span>
              <span>{formatChangeValue(change.new)}</span>
            </span>
          )}
        </li>
      ))}
    </ul>
  );
}

function CommentTombstone({ item }: { item: TimelineItem }): JSX.Element {
  void item;
  return (
    <p className="rounded-md bg-muted px-3 py-2 text-sm text-muted-foreground italic">
      This comment was deleted.
    </p>
  );
}

/** Comment text with @mentions in the primary colour. */
export function renderCommentSegments(
  body: string,
  people: MentionableItem[],
): Array<{ text: string; mention: boolean }> {
  const labels = people
    .map((entry) => entry.label)
    .filter((label) => label !== "")
    .sort((a, b) => b.length - a.length);
  if (labels.length === 0) return [{ text: body, mention: false }];
  const pattern = new RegExp(`(${labels.map(escapeRegExp).join("|")})`, "g");
  const segments: Array<{ text: string; mention: boolean }> = [];
  let last = 0;
  for (const match of body.matchAll(pattern)) {
    const index = match.index ?? 0;
    // Only highlight when the label follows an @ (the composer inserts
    // `@Name`); plain occurrences stay unstyled. The @ itself belongs to
    // the mention span, so the preceding chunk ends before it.
    const precededByAt = index > 0 && body[index - 1] === "@";
    const plainEnd = precededByAt ? index - 1 : index;
    if (plainEnd > last) segments.push({ text: body.slice(last, plainEnd), mention: false });
    segments.push({ text: match[0], mention: precededByAt });
    last = index + match[0].length;
  }
  if (last < body.length) segments.push({ text: body.slice(last), mention: false });
  return segments;
}

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function CommentBody({
  item,
  people,
  onSaveEdit,
  onDelete,
}: {
  item: TimelineItem;
  people: MentionableItem[];
} & RowCallbacks): JSX.Element {
  const userId = useSessionStore((state) => state.userId);
  const isAdmin = useIsTenantAdmin();
  const pushToast = useUiStore((state) => state.pushToast);
  const [editing, setEditing] = useState(false);
  const [confirmingDelete, setConfirmingDelete] = useState(false);
  const segments = useMemo(
    () => renderCommentSegments(item.body ?? "", people),
    [item.body, people],
  );
  const commentId = item.id.startsWith("comment:") ? item.id.slice("comment:".length) : null;
  const own = commentId !== null && userId !== null && item.actor.id === userId;
  const canDelete = own || (commentId !== null && isAdmin);
  const canEdit = own && commentId !== null;
  return (
    <div className="flex flex-col gap-2">
      <p className="rounded-md bg-muted px-3 py-2 text-sm break-words whitespace-pre-wrap">
        {segments.map((segment, index) =>
          segment.mention ? (
            // Mention labels are unique per person; the index breaks ties
            // when the same person is mentioned twice.
            // eslint-disable-next-line react/no-array-index-key
            <span key={index} className="font-medium text-primary">
              @{segment.text}
            </span>
          ) : (
            // eslint-disable-next-line react/no-array-index-key
            <span key={index}>{segment.text}</span>
          ),
        )}
        {item.edited === true && <span className="text-xs text-muted-foreground"> (edited)</span>}
      </p>
      {(canEdit === true || canDelete) && commentId !== null && (
        <CommentActions
          canEdit={canEdit}
          onEdit={() => setEditing(true)}
          onDelete={() => setConfirmingDelete(true)}
        />
      )}
      {editing && commentId !== null && (
        <CommentEditor
          initialBody={item.body ?? ""}
          onCancel={() => setEditing(false)}
          onSaved={() => setEditing(false)}
          patch={(body) => onSaveEdit(item.id, commentId, body)}
          onError={(message) =>
            pushToast({
              title: "Could not save your edit.",
              variant: "error",
              description: message,
            })
          }
        />
      )}
      {commentId !== null && canDelete && (
        <ConfirmDialog
          open={confirmingDelete}
          onOpenChange={setConfirmingDelete}
          title="Delete this comment?"
          description="The comment is replaced with a tombstone in the timeline."
          confirmLabel="Delete"
          onConfirm={() => {
            void onDelete(item.id, commentId);
          }}
        />
      )}
    </div>
  );
}

function CommentActions({
  canEdit,
  onEdit,
  onDelete,
}: {
  canEdit: boolean;
  onEdit: () => void;
  onDelete: () => void;
}): JSX.Element {
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          type="button"
          variant="ghost"
          size="icon"
          aria-label="Comment actions"
          className="min-h-[44px] min-w-[44px] self-start"
        >
          <Icon name="Ellipsis" className="size-4" aria-hidden="true" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start">
        {canEdit && <DropdownMenuItem onSelect={onEdit}>Edit</DropdownMenuItem>}
        <DropdownMenuItem onSelect={onDelete}>Delete</DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

function CommentEditor({
  initialBody,
  onCancel,
  onSaved,
  patch,
  onError,
}: {
  initialBody: string;
  onCancel: () => void;
  onSaved: (saved: CommentItem) => void;
  patch: (body: string) => Promise<CommentItem>;
  onError: (message: string) => void;
}): JSX.Element {
  const [body, setBody] = useState(initialBody);
  const [fieldError, setFieldError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const empty = body.trim() === "";
  return (
    <form
      className="flex flex-col gap-2"
      onSubmit={(event) => {
        event.preventDefault();
        if (empty || sending) return;
        setSending(true);
        setFieldError(null);
        void patch(body.trim())
          .then((saved) => onSaved(saved))
          .catch((caught: unknown) => {
            const inline = composerFieldError(caught);
            if (inline !== null) {
              setFieldError(inline);
            } else {
              onError(caught instanceof Error ? caught.message : "Save failed.");
            }
          })
          .finally(() => setSending(false));
      }}
    >
      <Textarea
        aria-label="Edit comment"
        value={body}
        onChange={(event) => setBody(event.target.value)}
        rows={3}
      />
      {fieldError !== null && (
        <p role="alert" className="text-sm text-destructive">
          {fieldError}
        </p>
      )}
      <div className="flex gap-2">
        <Button type="submit" size="sm" disabled={empty || sending}>
          {sending ? "Saving…" : "Save"}
        </Button>
        <Button type="button" size="sm" variant="ghost" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

/**
 * Extract the @-query before the cursor: the text after the last `@`
 * since whitespace or line start. Null when the cursor is not inside a
 * mention (the picker stays closed then).
 */
export function mentionQueryBeforeCursor(value: string, cursor: number): string | null {
  const head = value.slice(0, Math.max(0, cursor));
  const match = /(?:^|\s)@([A-Za-z0-9_ ]*)$/.exec(head);
  if (match === null) return null;
  return match[1] ?? "";
}

/** Replace the @-query before the cursor with the picked `@label `. */
export function applyMentionPick(
  value: string,
  cursor: number,
  label: string,
): { value: string; cursor: number } {
  const head = value.slice(0, Math.max(0, cursor));
  const tail = value.slice(Math.max(0, cursor));
  const at = head.lastIndexOf("@");
  if (at === -1) return { value, cursor };
  const next = `${head.slice(0, at)}@${label} ${tail}`;
  return { value: next, cursor: at + label.length + 2 };
}

/** Drop recorded mentions whose `@label` no longer appears in the body. */
export function pruneMentions(body: string, mentions: MentionSelection[]): MentionSelection[] {
  return mentions.filter((entry) => entry.label !== "" && body.includes(`@${entry.label}`));
}

function CommentComposer({
  entity,
  documentId,
}: {
  entity: string;
  documentId: string;
}): JSX.Element {
  const pushToast = useUiStore((state) => state.pushToast);
  const [body, setBody] = useState("");
  const [mentions, setMentions] = useState<MentionSelection[]>([]);
  const [mentionOpen, setMentionOpen] = useState(false);
  const [mentionQuery, setMentionQuery] = useState("");
  const [fieldError, setFieldError] = useState<string | null>(null);
  const [pending, setPending] = useState<Array<{ key: string; body: string }>>([]);
  const areaRef = useRef<HTMLTextAreaElement | null>(null);
  const create = useCreateComment(entity, documentId);
  const mentionable = useMentionable(entity, documentId, mentionQuery);
  const people = useMemo(() => mentionable.data?.items ?? [], [mentionable.data]);
  const empty = body.trim() === "";
  const sending = create.isPending || pending.length > 0;

  function updateBody(next: string, cursor: number | null): void {
    setBody(next);
    setMentions((current) => pruneMentions(next, current));
    if (cursor === null) {
      setMentionOpen(false);
      return;
    }
    const query = mentionQueryBeforeCursor(next, cursor);
    if (query === null) {
      setMentionOpen(false);
    } else {
      setMentionQuery(query);
      setMentionOpen(true);
    }
  }

  function pickMention(entry: { id: string; label: string }): void {
    const area = areaRef.current;
    const cursor = area?.selectionStart ?? body.length;
    const applied = applyMentionPick(body, cursor, entry.label);
    setMentions((current) => {
      const kept = pruneMentions(applied.value, current);
      if (kept.some((item) => item.id === entry.id)) return kept;
      return [...kept, { id: entry.id, label: entry.label }];
    });
    setBody(applied.value);
    setMentionOpen(false);
    // The caret must land after the inserted mention: schedule after the
    // rerender instead of fighting React's controlled update.
    requestAnimationFrame(() => {
      area?.focus();
      area?.setSelectionRange(applied.cursor, applied.cursor);
    });
  }

  async function submit(): Promise<void> {
    if (empty || create.isPending) return;
    const trimmed = body.trim();
    const kept = pruneMentions(trimmed, mentions);
    const key = `${Date.now()}:${trimmed.length}`;
    setFieldError(null);
    setPending((current) => [...current, { key, body: trimmed }]);
    try {
      await create.mutateAsync({ body: trimmed, mentions: kept });
      setBody("");
      setMentions([]);
      setMentionOpen(false);
    } catch (caught) {
      const inline = composerFieldError(caught);
      if (inline !== null) {
        setFieldError(inline);
      } else {
        pushToast({
          title: "Could not post your comment.",
          variant: "error",
          description: caught instanceof Error ? caught.message : undefined,
        });
      }
    } finally {
      setPending((current) => current.filter((item) => item.key !== key));
    }
  }

  return (
    <form
      aria-label="Add a comment"
      className="flex flex-col gap-2"
      onSubmit={(event) => {
        event.preventDefault();
        void submit();
      }}
    >
      <Popover open={mentionOpen} onOpenChange={setMentionOpen}>
        <PopoverAnchor asChild>
          <Textarea
            ref={areaRef}
            aria-label="Write a comment"
            placeholder="Write a comment… type @ to mention"
            value={body}
            rows={3}
            onChange={(event) =>
              updateBody(event.target.value, event.target.selectionStart ?? null)
            }
            onKeyDown={(event: ReactKeyboardEvent<HTMLTextAreaElement>) => {
              if (event.key === "Escape" && mentionOpen) {
                event.stopPropagation();
                setMentionOpen(false);
              }
            }}
          />
        </PopoverAnchor>
        <PopoverContent
          className="w-64 p-0"
          align="start"
          onOpenAutoFocus={(event) => event.preventDefault()}
        >
          <Command
            aria-label="Mention someone"
            filter={(value, search) => (value.toLowerCase().includes(search.toLowerCase()) ? 1 : 0)}
          >
            <CommandInput
              aria-label="Search people"
              placeholder="Search people…"
              value={mentionQuery}
              onValueChange={(next) => {
                setMentionQuery(next);
                const area = areaRef.current;
                if (area !== null) {
                  const cursor = area.selectionStart ?? body.length;
                  const head = body.slice(0, cursor);
                  const at = head.lastIndexOf("@");
                  if (at !== -1) {
                    const nextBody = `${head.slice(0, at + 1)}${next}${body.slice(cursor)}`;
                    setBody(nextBody);
                  }
                }
              }}
            />
            <CommandList>
              {mentionable.isPending ? (
                <p role="status" className="px-3 py-2 text-sm text-muted-foreground">
                  Loading people…
                </p>
              ) : mentionable.isError ? (
                <p role="alert" className="px-3 py-2 text-sm text-muted-foreground">
                  Could not load people.
                </p>
              ) : (
                <>
                  <CommandEmpty>No people found.</CommandEmpty>
                  <CommandGroup>
                    {people.map((person) => (
                      <CommandItem
                        key={person.id}
                        value={person.label}
                        onSelect={() => pickMention(person)}
                        onMouseDown={(event) => {
                          // Pointer selection must win over the textarea
                          // blur that would close the popover first.
                          event.preventDefault();
                          pickMention(person);
                        }}
                      >
                        <Icon name="AtSign" className="size-4" aria-hidden="true" />
                        {person.label}
                      </CommandItem>
                    ))}
                  </CommandGroup>
                </>
              )}
            </CommandList>
          </Command>
        </PopoverContent>
      </Popover>
      {keptMentions(mentions, body).length > 0 && (
        <p className="text-xs text-muted-foreground">
          Mentioning{" "}
          {keptMentions(mentions, body)
            .map((entry) => `@${entry.label}`)
            .join(", ")}
        </p>
      )}
      {fieldError !== null && (
        <p role="alert" className="text-sm text-destructive">
          {fieldError}
        </p>
      )}
      {pending.map((item) => (
        <p
          key={item.key}
          role="status"
          aria-label="Sending comment"
          className="rounded-md bg-muted px-3 py-2 text-sm opacity-70"
        >
          {item.body}
        </p>
      ))}
      <Button
        type="submit"
        size="sm"
        disabled={empty || sending}
        className="min-h-[44px] self-start"
      >
        {sending ? "Sending…" : "Comment"}
      </Button>
    </form>
  );
}

/** Mentions still present in the composer body (shown as a hint). */
function keptMentions(mentions: MentionSelection[], body: string): MentionSelection[] {
  return pruneMentions(body, mentions);
}

/** Delete-comment mutation used by tombstone rows (kept separate for tests). */
export function useDeleteComment(entity: string, documentId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (commentId: string) => getApi().deleteComment(entity, documentId, commentId),
    onSuccess: (_data, commentId) => {
      queryClient.setQueryData<TimelineCache | undefined>(
        activityKeys.timeline(entity, documentId),
        (previous) => tombstoneTimelineComment(previous, commentId) ?? previous,
      );
    },
  });
}

/** Patch-comment mutation used by inline editors (kept separate for tests). */
export function usePatchComment(entity: string, documentId: string) {
  return useMutation({
    mutationFn: ({ commentId, body }: { commentId: string; body: string }) =>
      getApi().patchComment(entity, documentId, commentId, { body }),
  });
}

/** Re-exported for tests: removes an optimistic comment from the cache. */
export { removeTimelineComment as removeOptimisticComment };
void ApiError;
