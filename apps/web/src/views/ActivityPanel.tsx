import {
  activityKeys,
  useIsTenantAdmin,
  fieldLabel,
  useI18n,
  useSessionStore,
  useUiStore,
  type CommentItem,
  type FieldDef,
  type I18nContextValue,
  type MentionableItem,
  type TimelineChange,
  type TimelineItem,
  formatDate,
  formatDateTime,
  parseMoment,
} from "@justerp/engine";
import {
  Button,
  Command,
  CommandGroup,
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
  FieldText,
  amountCurrency,
  inCurrency,
} from "@justerp/ui";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  memo,
  useMemo,
  useRef,
  useState,
  type JSX,
  type KeyboardEvent as ReactKeyboardEvent,
} from "react";
import { flushSync } from "react-dom";
import { getApi } from "../app/api.js";
import {
  actorDisplayName,
  composerFieldError,
  isTimelineItem,
  removeTimelineComment,
  useCreateComment,
  useMentionable,
  useTimeline,
  tombstoneTimelineComment,
  type MentionSelection,
  type TimelineCache,
} from "../engine/activity.js";
import { failureToRepeat, isSuspension } from "../engine/writeFailure.js";
import { useLinkExtras } from "./linkExtras.js";

const NO_FIELDS: FieldDef[] = [];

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
  /** Fields of the document, to show changed values like the form does. */
  fields?: FieldDef[];
  /** The document, which says what currency its amounts are in. */
  doc?: Record<string, unknown>;
}

/**
 * Document activity: a comment composer plus the merged timeline feed
 * (`ARCHITECTURE.md` §19, §20). Beside the form on wide screens, a
 * section below it on narrow ones — the parent controls placement.
 * Memoised, because the form around it renders at every keystroke.
 */
export const ActivityPanel = memo(function ActivityPanel({
  entity,
  documentId,
  fields = NO_FIELDS,
  doc,
}: ActivityPanelProps): JSX.Element {
  const { t } = useI18n();
  const timeline = useTimeline(entity, documentId);
  const mentionable = useMentionable(entity, documentId, "");
  const queryClient = useQueryClient();
  const pushToast = useUiStore((state) => state.pushToast);
  const patch = usePatchComment(entity, documentId);
  const remove = useDeleteComment(entity, documentId);
  const people = useMemo(() => mentionable.data?.items ?? [], [mentionable.data]);
  const items = useMemo(
    // Malformed rows (a catch-all mock answering the timeline route with
    // a document list, a truncated row) never reach the rows below: the
    // feed drops them so the form keeps working (issue 168 follow-up).
    () =>
      timeline.data?.pages.flatMap((page) =>
        (Array.isArray(page.items) ? page.items : []).filter(isTimelineItem),
      ) ?? [],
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
        title: t("activity.comment.delete_failed"),
        variant: "error",
        description: caught instanceof Error ? caught.message : undefined,
      });
      throw caught;
    }
  }

  return (
    <div className="flex flex-col gap-4">
      <CommentComposer entity={entity} documentId={documentId} />
      {timeline.isPending ? (
        <div role="status" aria-label={t("activity.loading")} className="flex flex-col gap-3">
          <span className="sr-only">{t("activity.loading")}</span>
          <Skeleton className="h-12 w-full" />
          <Skeleton className="h-12 w-full" />
          <Skeleton className="h-12 w-11/12" />
        </div>
      ) : timeline.isError ? (
        <div role="alert" className="flex flex-col gap-2">
          <p className="text-sm text-muted-foreground">
            {t("activity.failed")} {timeline.error instanceof Error ? timeline.error.message : ""}
          </p>
          <Button type="button" variant="outline" size="sm" onClick={() => void timeline.refetch()}>
            {t("activity.retry")}
          </Button>
        </div>
      ) : items.length === 0 ? (
        <p role="status" className="text-sm text-muted-foreground">
          {t("activity.empty")}
        </p>
      ) : (
        <>
          <ol className="relative flex flex-col gap-4 border-l border-border pl-0">
            {items.map((item) => (
              <TimelineRow
                key={item.id}
                item={item}
                people={people}
                fields={fields}
                doc={doc}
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
              {t(timeline.isFetchingNextPage ? "activity.loading" : "activity.load_older")}
            </Button>
          )}
        </>
      )}
    </div>
  );
});

/** Relative age ("2 min ago") with the absolute time on hover (issue 168). */
export function formatRelativeTime(
  at: string,
  { t, language }: Pick<I18nContextValue, "t" | "language">,
  now: number = Date.now(),
): string {
  const then = new Date(at).getTime();
  if (Number.isNaN(then)) return at;
  const seconds = Math.max(0, Math.floor((now - then) / 1000));
  if (seconds < 60) return t("activity.time.now");
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return t("activity.time.minutes", { count: minutes });
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return t("activity.time.hours", { count: hours });
  const days = Math.floor(hours / 24);
  if (days < 30) return t("activity.time.days", { count: days });
  return formatDate(new Date(at), language);
}

/** Absolute timestamp for the `title` tooltip. */
export function formatAbsoluteTime(at: string, language: string): string {
  return parseMoment(at) === null ? at : formatDateTime(at, language);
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

interface ChangeContext {
  fields: FieldDef[];
  doc: Record<string, unknown> | undefined;
}

interface RowCallbacks {
  onSaveEdit: (timelineId: string, commentId: string, body: string) => Promise<CommentItem>;
  onDelete: (timelineId: string, commentId: string) => Promise<void>;
}

function TimelineRow({
  item,
  people,
  fields,
  doc,
  onSaveEdit,
  onDelete,
}: { item: TimelineItem; people: MentionableItem[] } & ChangeContext & RowCallbacks): JSX.Element {
  const { t, language } = useI18n();
  const userId = useSessionStore((state) => state.userId);
  const name = actorDisplayName(item, people, t("activity.someone"));
  const own = userId !== null && item.actor.id !== null && item.actor.id === userId;
  const when = formatRelativeTime(item.at, { t, language });
  const absolute = formatAbsoluteTime(item.at, language);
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
          <span className="font-medium" title={own ? name : undefined}>
            {own ? t("activity.you") : name}
          </span>{" "}
          <span className="text-muted-foreground">{headlineFor(item, fields, t)}</span>{" "}
          <time dateTime={item.at} title={absolute} className="text-xs text-muted-foreground">
            {when}
          </time>
        </p>
        <ItemBody
          item={item}
          people={people}
          fields={fields}
          doc={doc}
          onSaveEdit={onSaveEdit}
          onDelete={onDelete}
        />
      </div>
    </li>
  );
}

/** One-line summary per timeline kind. */
function headlineFor(item: TimelineItem, fields: FieldDef[], t: I18nContextValue["t"]): string {
  if (item.kind === "comment") {
    return t(item.deleted === true ? "activity.comment_deleted" : "activity.commented");
  }
  const table = fields.find((field) => field.name === item.child?.field);
  if (table !== undefined && (item.kind === "created" || item.kind === "deleted")) {
    return t(`activity.row_${item.kind}`, { table: fieldLabel(table) });
  }
  if (table !== undefined && item.kind === "updated") {
    return t("activity.row_updated", { table: fieldLabel(table) });
  }
  return t(`activity.${item.kind}`);
}

/** Plain-text value rendering; never a raw object dump. */
export function formatChangeValue(value: unknown, empty: string): string {
  if (value === null || value === undefined || value === "") return empty;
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
  fields,
  doc,
  onSaveEdit,
  onDelete,
}: {
  item: TimelineItem;
  people: MentionableItem[];
} & ChangeContext &
  RowCallbacks): JSX.Element | null {
  if (item.kind === "comment") {
    if (item.deleted === true || item.body === undefined) {
      return <CommentTombstone item={item} />;
    }
    return <CommentBody item={item} people={people} onSaveEdit={onSaveEdit} onDelete={onDelete} />;
  }
  const changes = item.changes ?? [];
  if (changes.length === 0) return null;
  const child = item.child;
  const defs =
    child === undefined
      ? fields
      : (fields.find((field) => field.name === child.field)?.options?.fields ?? []);
  return (
    <ul className="flex flex-col gap-1">
      {changes.map((change, index) => (
        // Field names are unique per change entry; the index only breaks
        // ties for child-table rows that touch the same field twice.
        // eslint-disable-next-line react/no-array-index-key
        <li key={`${change.field}:${index}`} className="text-sm break-words">
          <Change
            change={change}
            action={item.action}
            def={defs.find((field) => field.name === change.field)}
            doc={doc}
          />
        </li>
      ))}
    </ul>
  );
}

/** The label of a field every record has; another one brings its own. */
function standardLabel(change: TimelineChange, t: I18nContextValue["t"]): string {
  if (change.field === "name") return t("activity.field.name");
  if (change.field === "workflow_state") return t("activity.field.workflow_state");
  return change.label;
}

/** "Label: before → after"; of a new or deleted record only the value it has or had. */
function Change({
  change,
  action,
  def,
  doc,
}: {
  change: TimelineChange;
  action: string;
  def: FieldDef | undefined;
  doc: Record<string, unknown> | undefined;
}): JSX.Element {
  const { t } = useI18n();
  const label = def === undefined ? standardLabel(change, t) : fieldLabel(def);
  const isStatus = isStatusField(change.field, change.label);
  const show = (value: unknown, tone: "neutral" | "info"): JSX.Element => {
    const text = <ChangeValue def={def} value={value} doc={doc} />;
    if (isStatus) return <StatusBadge tone={tone}>{text}</StatusBadge>;
    return <span className={tone === "neutral" ? "text-muted-foreground" : undefined}>{text}</span>;
  };
  return (
    <span className={isStatus ? "inline-flex flex-wrap items-center gap-1" : undefined}>
      <span className="text-muted-foreground">{label}: </span>
      {action === "insert" ? null : show(change.old, "neutral")}
      {action === "insert" || action === "delete" ? null : (
        <span aria-hidden="true" className="text-muted-foreground">
          {" → "}
        </span>
      )}
      {action === "delete" ? null : show(change.new, "info")}
    </span>
  );
}

/** A changed value as the form shows it; a field the metadata does not know as plain text. */
function ChangeValue({
  def,
  value,
  doc,
}: {
  def: FieldDef | undefined;
  value: unknown;
  doc: Record<string, unknown> | undefined;
}): JSX.Element {
  const { t, language } = useI18n();
  const linkExtras = useLinkExtras();
  const empty = t("activity.empty_value");
  if (def === undefined) return <>{formatChangeValue(value, empty)}</>;
  return (
    <FieldText
      def={inCurrency(def, amountCurrency(def, doc))}
      value={value}
      empty={empty}
      locale={language}
      loadLabel={linkExtras(def).loadLabel}
    />
  );
}

function CommentTombstone(_props: { item: TimelineItem }): JSX.Element {
  const { t } = useI18n();
  return (
    <p className="rounded-md bg-muted px-3 py-2 text-sm text-muted-foreground italic">
      {t("activity.comment.deleted")}
    </p>
  );
}

/**
 * Comment text with @mentions in the primary colour.
 *
 * When `mentionIds` (the stored ids from the comment payload) is given,
 * only those people's labels highlight, matched by id; otherwise every
 * known label highlights (legacy path for bodies without stored ids).
 */
export function renderCommentSegments(
  body: string,
  people: MentionableItem[],
  mentionIds?: string[],
): { text: string; mention: boolean }[] {
  const pool =
    mentionIds === undefined ? people : people.filter((entry) => mentionIds.includes(entry.id));
  // Labels arrive typed as strings, but a misbehaving backend can send
  // anything; only real non-empty strings may reach the RegExp builder.
  const labels = pool
    .map((entry) => entry.label)
    .filter((label): label is string => typeof label === "string" && label !== "")
    .sort((a, b) => b.length - a.length);
  if (labels.length === 0) return [{ text: body, mention: false }];
  const pattern = new RegExp(`(${labels.map(escapeRegExp).join("|")})`, "g");
  const segments: { text: string; mention: boolean }[] = [];
  let last = 0;
  for (const match of body.matchAll(pattern)) {
    // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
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
  const { t } = useI18n();
  const userId = useSessionStore((state) => state.userId);
  const isAdmin = useIsTenantAdmin();
  const pushToast = useUiStore((state) => state.pushToast);
  const [editing, setEditing] = useState(false);
  const [confirmingDelete, setConfirmingDelete] = useState(false);
  const segments = useMemo(
    () => renderCommentSegments(item.body ?? "", people, item.mentions),
    [item.body, item.mentions, people],
  );
  const commentId = item.id.startsWith("comment:") ? item.id.slice("comment:".length) : null;
  const own = commentId !== null && userId !== null && item.actor.id === userId;
  const canDelete = own || (commentId !== null && isAdmin);
  // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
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
            // eslint-disable-next-line react/no-array-index-key -- plain text segments have no id; the list is static per render
            <span key={index}>{segment.text}</span>
          ),
        )}
        {item.edited === true && (
          <span className="text-xs text-muted-foreground"> {t("activity.comment.edited")}</span>
        )}
      </p>
      {/* eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime */}
      {(canEdit || canDelete) && commentId !== null && (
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
              title: t("activity.comment.edit_failed"),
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
          title={t("activity.comment.delete_title")}
          description={t("activity.comment.delete_body")}
          confirmLabel={t("activity.comment.delete")}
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
  const { t } = useI18n();
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          type="button"
          variant="ghost"
          size="icon"
          aria-label={t("activity.comment.actions")}
          className="min-h-[44px] min-w-[44px] self-start"
        >
          <Icon name="Ellipsis" className="size-4" aria-hidden="true" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start">
        {canEdit && (
          <DropdownMenuItem onSelect={onEdit}>{t("activity.comment.edit")}</DropdownMenuItem>
        )}
        <DropdownMenuItem onSelect={onDelete}>{t("activity.comment.delete")}</DropdownMenuItem>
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
  const { t } = useI18n();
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
              onError(caught instanceof Error ? caught.message : t("activity.comment.edit_failed"));
            }
          })
          .finally(() => setSending(false));
      }}
    >
      <Textarea
        aria-label={t("activity.comment.edit_label")}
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
          {t(sending ? "form.actions.saving" : "form.actions.save")}
        </Button>
        <Button type="button" size="sm" variant="ghost" onClick={onCancel}>
          {t("activity.comment.cancel")}
        </Button>
      </div>
    </form>
  );
}

export interface MentionTrigger {
  /** Index of the `@` that opened the picker. */
  index: number;
  /** Text between that `@` and the caret (the filter query). */
  query: string;
}

/** Alphanumerics that disqualify a preceding character as a trigger. */
const TRIGGER_PRECEDING = /[A-Za-z0-9]/;

/** Whitespace ends the token the caret is inside. */
const TOKEN_BOUNDARY = /\s/;

/**
 * Find the mention trigger before the caret: the `@` of the current
 * whitespace-delimited token. Null when the cursor is not inside a
 * mention (the picker stays closed then).
 *
 * An `@` preceded by a letter or digit is not a trigger, so e-mail
 * addresses never open the picker; `(@dem` does, `a@b` does not. The
 * query is the text between the trigger and the caret and may contain
 * `@`, dots and dashes (labels are e-mail addresses in some tenants).
 */
export function findMentionTrigger(value: string, caret: number): MentionTrigger | null {
  const head = value.slice(0, Math.max(0, caret));
  let start = head.length;
  while (start > 0 && !TOKEN_BOUNDARY.test(head[start - 1] ?? "")) start -= 1;
  const at = head.indexOf("@", start);
  if (at === -1) return null;
  if (at > 0 && TRIGGER_PRECEDING.test(head[at - 1] ?? "")) return null;
  return { index: at, query: head.slice(at + 1) };
}

/**
 * Replace exactly `[triggerIndex, caret)` with `@label ` and put the
 * caret after it. The query text is discarded whole, so labels that
 * contain `@` (e-mail-style display names) cannot duplicate.
 */
export function applyMentionPick(
  value: string,
  triggerIndex: number,
  caret: number,
  label: string,
): { value: string; cursor: number } {
  const safeCaret = Math.max(triggerIndex, caret);
  const next = `${value.slice(0, triggerIndex)}@${label} ${value.slice(safeCaret)}`;
  return { value: next, cursor: triggerIndex + label.length + 2 };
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
  const { t } = useI18n();
  const pushToast = useUiStore((state) => state.pushToast);
  const [body, setBody] = useState("");
  const [mentions, setMentions] = useState<MentionSelection[]>([]);
  const [mentionOpen, setMentionOpen] = useState(false);
  const [trigger, setTrigger] = useState<MentionTrigger | null>(null);
  const [activeIndex, setActiveIndex] = useState(0);
  const [fieldError, setFieldError] = useState<string | null>(null);
  const [pending, setPending] = useState<{ key: string; body: string }[]>([]);
  const areaRef = useRef<HTMLTextAreaElement | null>(null);
  const create = useCreateComment(entity, documentId);
  const mentionable = useMentionable(entity, documentId, trigger?.query ?? "");
  const people = useMemo(() => mentionable.data?.items ?? [], [mentionable.data]);
  const empty = body.trim() === "";
  const sending = create.isPending || pending.length > 0;
  // Client-side filter over the server-matched members so keyboard and
  // pointer selection agree on one deterministic order.
  const candidates = useMemo(() => {
    const query = (trigger?.query ?? "").toLowerCase();
    if (query === "") return people;
    return people.filter((person) => person.label.toLowerCase().includes(query));
  }, [people, trigger]);
  const activeCandidate =
    candidates.length === 0 ? undefined : candidates[Math.min(activeIndex, candidates.length - 1)];

  function updateBody(next: string, cursor: number | null): void {
    setBody(next);
    setMentions((current) => pruneMentions(next, current));
    if (cursor === null) {
      setMentionOpen(false);
      setTrigger(null);
      return;
    }
    const found = findMentionTrigger(next, cursor);
    if (found === null) {
      setMentionOpen(false);
      setTrigger(null);
    } else {
      // A new query resets the highlight to the first candidate.
      if (trigger?.query !== found.query) setActiveIndex(0);
      setTrigger(found);
      setMentionOpen(true);
    }
  }

  function pickMention(entry: { id: string; label: string }): void {
    const area = areaRef.current;
    const caret =
      trigger === null
        ? (area?.selectionStart ?? body.length)
        : trigger.index + trigger.query.length + 1;
    const at = trigger === null ? body.lastIndexOf("@", caret) : trigger.index;
    const applied = applyMentionPick(body, at === -1 ? caret : at, caret, entry.label);
    setMentions((current) => {
      const kept = pruneMentions(applied.value, current);
      if (kept.some((item) => item.id === entry.id)) return kept;
      return [...kept, { id: entry.id, label: entry.label }];
    });
    // Flush the new value synchronously so the caret lands after the
    // inserted mention in the same task: a deferred restore could yank
    // the caret back over text the user typed meanwhile.
    flushSync(() => {
      setBody(applied.value);
    });
    setMentionOpen(false);
    setTrigger(null);
    setActiveIndex(0);
    area?.focus();
    area?.setSelectionRange(applied.cursor, applied.cursor);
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
      // What was typed since is the next comment.
      setBody((current) => (current === body ? "" : current));
      setMentionOpen(false);
    } catch (caught) {
      if (isSuspension(caught)) return;
      const inline = composerFieldError(caught);
      if (inline !== null) {
        setFieldError(inline);
      } else {
        const again = failureToRepeat(caught, t);
        pushToast({
          // "Could not post" would claim to know it.
          title: again ?? t("activity.comment.post_failed"),
          variant: "error",
          description: again === null && caught instanceof Error ? caught.message : undefined,
        });
      }
    } finally {
      setPending((current) => current.filter((item) => item.key !== key));
    }
  }

  return (
    <form
      aria-label={t("activity.comment.add")}
      className="flex flex-col gap-2"
      onSubmit={(event) => {
        event.preventDefault();
        void submit();
      }}
    >
      <Popover open={mentionOpen} onOpenChange={setMentionOpen}>
        <PopoverAnchor asChild>
          {/* Textbox + listbox-popup pattern: neither `role="combobox"`
              nor `aria-expanded` is allowed on a textarea (axe
              aria-allowed-role / aria-allowed-attr), so the native
              textbox role carries `aria-haspopup`, `aria-autocomplete`,
              `aria-controls` and `aria-activedescendant` instead; the
              popup refs only render while open so the ids resolve. */}
          <Textarea
            ref={areaRef}
            aria-label={t("activity.comment.write")}
            placeholder={t("activity.comment.placeholder")}
            value={body}
            rows={3}
            aria-autocomplete="list"
            aria-haspopup="listbox"
            aria-controls={mentionOpen ? "mention-listbox" : undefined}
            aria-activedescendant={
              mentionOpen && activeCandidate !== undefined
                ? `mention-option-${activeCandidate.id}`
                : undefined
            }
            onChange={(event) =>
              // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- jsdom and older browsers can lack this API although lib.dom types it as always present
              updateBody(event.target.value, event.target.selectionStart ?? null)
            }
            onKeyDown={(event: ReactKeyboardEvent<HTMLTextAreaElement>) => {
              if (!mentionOpen) return;
              if (event.key === "ArrowDown" || event.key === "ArrowUp") {
                // The list owns vertical navigation while open; the
                // textarea keeps focus so typing keeps filtering.
                event.preventDefault();
                if (candidates.length === 0) return;
                const step = event.key === "ArrowDown" ? 1 : -1;
                setActiveIndex((activeIndex + step + candidates.length) % candidates.length);
              } else if (event.key === "Enter" || event.key === "Tab") {
                if (activeCandidate !== undefined) {
                  // Select into the composer instead of the textarea:
                  // no newline, no focus change on Tab.
                  event.preventDefault();
                  pickMention(activeCandidate);
                }
              } else if (event.key === "Escape") {
                event.stopPropagation();
                setMentionOpen(false);
                setTrigger(null);
              }
            }}
          />
        </PopoverAnchor>
        <PopoverContent
          className="w-64 p-0"
          align="start"
          onOpenAutoFocus={(event) => event.preventDefault()}
        >
          <Command aria-label={t("activity.mention.label")} shouldFilter={false}>
            <CommandList
              id="mention-listbox"
              role="listbox"
              aria-label={t("activity.mention.label")}
            >
              {mentionable.isPending ? (
                <p role="status" className="px-3 py-2 text-sm text-muted-foreground">
                  {t("activity.mention.loading")}
                </p>
              ) : mentionable.isError ? (
                <p role="alert" className="px-3 py-2 text-sm text-muted-foreground">
                  {t("activity.mention.failed")}
                </p>
              ) : candidates.length === 0 ? (
                <p role="status" className="px-3 py-2 text-sm text-muted-foreground">
                  {t("activity.mention.none")}
                </p>
              ) : (
                <CommandGroup>
                  {candidates.map((person, index) => (
                    <CommandItem
                      key={person.id}
                      id={`mention-option-${person.id}`}
                      value={person.label}
                      aria-selected={index === Math.min(activeIndex, candidates.length - 1)}
                      className={
                        index === Math.min(activeIndex, candidates.length - 1)
                          ? "bg-accent text-accent-foreground"
                          : undefined
                      }
                      onMouseMove={() => setActiveIndex(index)}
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
              )}
            </CommandList>
          </Command>
        </PopoverContent>
      </Popover>
      {keptMentions(mentions, body).length > 0 && (
        <p className="text-xs text-muted-foreground">
          {t("activity.mention.summary", {
            people: keptMentions(mentions, body)
              .map((entry) => `@${entry.label}`)
              .join(", "),
          })}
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
          aria-label={t("activity.comment.sending")}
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
        {t(sending ? "activity.comment.sending" : "activity.comment.send")}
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
