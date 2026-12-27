import {
  ApiError,
  activityKeys,
  isAnswerGone,
  RepeatSafeWrite,
  useSessionStore,
  type CommentItem,
  type MentionableItem,
  type TimelineItem,
} from "@justerp/engine";
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo } from "react";
import { getApi } from "../app/api.js";

/** Timeline page size for the Activity panel feed (issue 168). */
export const ACTIVITY_PAGE_SIZE = 50;

export interface MentionSelection {
  id: string;
  label: string;
}

/**
 * Keyset-paginated document history, newest first (`ARCHITECTURE.md`
 * §19). Comments arrive merged in the same stream; `fetchNextPage`
 * follows `next_cursor` behind the "Load older" button. Gated on
 * sign-in like every other resource hook.
 */
export function useTimeline(entity: string, documentId: string | null) {
  const tenantId = useSessionStore((state) => state.tenantId);
  return useInfiniteQuery({
    queryKey:
      documentId === null
        ? (["activity", "timeline", "none"] as const)
        : activityKeys.timeline(entity, documentId),
    enabled: tenantId !== null && entity !== "" && documentId !== null,
    initialPageParam: undefined as string | undefined,
    queryFn: ({ pageParam, signal }) =>
      getApi().getTimeline(entity, documentId ?? "", {
        limit: ACTIVITY_PAGE_SIZE,
        ...(pageParam === undefined ? {} : { cursor: pageParam }),
        signal,
      }),
    getNextPageParam: (page) => page.next_cursor ?? undefined,
  });
}

/**
 * Mentionable members for the comment composer: tenant members who may
 * read the document (`ARCHITECTURE.md` §20). The query text keys the
 * cache; blank queries list everybody (up to the server max).
 */
export function useMentionable(entity: string, documentId: string | null, query: string) {
  const tenantId = useSessionStore((state) => state.tenantId);
  const needle = query.trim();
  return useQuery({
    queryKey:
      documentId === null
        ? (["activity", "mentionable", "none"] as const)
        : activityKeys.mentionable(entity, documentId, needle),
    enabled: tenantId !== null && entity !== "" && documentId !== null,
    staleTime: 30_000,
    queryFn: ({ signal }): Promise<{ items: MentionableItem[] }> =>
      getApi().listMentionable(entity, documentId ?? "", {
        ...(needle === "" ? {} : { q: needle }),
        signal,
      }),
  });
}

/** Kinds the Activity feed knows how to render (`ARCHITECTURE.md` §19).
 * Items with any other kind are skipped: a mocked or misbehaving backend
 * must never take down the form (issue 168 follow-up). */
const KNOWN_TIMELINE_KINDS: ReadonlySet<string> = new Set([
  "created",
  "updated",
  "submitted",
  "cancelled",
  "amended",
  "deleted",
  "system",
  "comment",
]);

/** Runtime guard for timeline items: the feed renders only well-formed
 * items (object with a known kind, an actor object and a timestamp).
 * Anything else — a document list from a catch-all mock, a truncated
 * row — is dropped before render so the form keeps working. */
export function isTimelineItem(value: unknown): value is TimelineItem {
  if (typeof value !== "object" || value === null) return false;
  const item = value as Record<string, unknown>;
  if (typeof item.id !== "string") return false;
  if (typeof item.kind !== "string" || !KNOWN_TIMELINE_KINDS.has(item.kind)) return false;
  if (typeof item.actor !== "object" || item.actor === null) return false;
  if (typeof item.at !== "string") return false;
  return true;
}

/** Display name for a timeline actor; never a raw UUID (issue 168).
 *
 * Prefers the server-resolved ``actor.label``; falls back to the
 * mentionable list so optimistic items still resolve, then `someone`, the word for
 * a person nobody knows.
 * Null-safe: malformed items are filtered by ``isTimelineItem``, but the
 * lookups must not throw even if one slips through.
 */
export function actorDisplayName(
  item: Pick<TimelineItem, "actor">,
  people: MentionableItem[],
  someone: string,
): string {
  const actor = item.actor as TimelineItem["actor"] | null | undefined;
  const label = actor?.label;
  if (typeof label === "string" && label.trim() !== "") return label;
  const id = actor?.id ?? null;
  if (id !== null) {
    const hit = people.find((entry) => entry.id === id);
    if (hit !== undefined && hit.label !== "") return hit.label;
  }
  return someone;
}

/** Display name for a comment author; never a raw UUID (issue 168).
 *
 * Prefers the server-resolved ``author.label``; falls back to the
 * mentionable list so optimistic items still resolve, then `someone`.
 */
export function authorDisplayName(
  comment: Pick<CommentItem, "author" | "mentions">,
  mentionable: MentionableItem[],
  someone: string,
): string {
  const author = comment.author as CommentItem["author"] | null | undefined;
  const label = author?.label;
  if (typeof label === "string" && label.trim() !== "") return label;
  const id = author?.id ?? null;
  if (id === null) return someone;
  const hit = mentionable.find((entry) => entry.id === id);
  if (hit !== undefined && hit.label !== "") return hit.label;
  return someone;
}

export interface CreateCommentInput {
  body: string;
  mentions: MentionSelection[];
}

/**
 * Posts comments, each once. After a lost answer the earlier text may have been
 * posted too. It is there for everybody to read, so a text written since is a
 * comment of its own. The earlier one may have been edited or deleted by now, or
 * the API no longer keeps the answer to it: `timeline.reload` gets the truth.
 */
function commentPoster(
  entity: string,
  documentId: string,
  timeline: { add: (saved: CommentItem) => void; reload: () => void },
): (input: CreateCommentInput) => Promise<void> {
  const write = new RepeatSafeWrite<CreateCommentInput, CommentItem | null>(
    (input, idempotencyKey) =>
      getApi().createComment(
        entity,
        documentId,
        { body: input.body, mentions: input.mentions.map((entry) => entry.id) },
        { idempotencyKey },
      ),
    // It may have been changed or deleted since: the timeline shows what there is.
    () => Promise.resolve(null),
  );
  const send = async (input: CreateCommentInput): Promise<CommentItem | null> => {
    try {
      const { answer, earlier } = await write.run(input);
      if (earlier === null) return answer;
    } catch (caught) {
      if (!isAnswerGone(caught)) throw caught;
      write.forget();
    }
    return await send(input);
  };
  return async function post(input) {
    const wasOpen = write.isOpen;
    try {
      const saved = await send(input);
      if (saved !== null) timeline.add(saved);
    } finally {
      if (wasOpen) timeline.reload();
    }
  };
}

/**
 * Post a comment with an optimistic insert: the item appears immediately
 * with a pending marker and rolls back with a toast on error (issue 168).
 * Resolves once it is saved, so the composer can clear.
 */
export function useCreateComment(entity: string, documentId: string) {
  const queryClient = useQueryClient();
  const post = useMemo(() => {
    const queryKey = activityKeys.timeline(entity, documentId);
    return commentPoster(entity, documentId, {
      add: (saved) =>
        queryClient.setQueryData<TimelineCache | undefined>(queryKey, (previous) =>
          appendTimelineComment(previous, saved),
        ),
      reload: () => void queryClient.invalidateQueries({ queryKey }),
    });
  }, [entity, documentId, queryClient]);
  return useMutation({ mutationFn: post });
}

export interface TimelinePage {
  items: TimelineItem[];
  next_cursor: string | null;
}

export interface TimelineCache {
  pages: TimelinePage[];
  pageParams: unknown[];
}

/** Insert the saved comment at the head of the cached timeline pages. */
export function appendTimelineComment(
  previous: TimelineCache | undefined,
  saved: CommentItem,
): TimelineCache {
  const item: TimelineItem = {
    id: `comment:${saved.id}`,
    kind: "comment",
    action: "create",
    actor:
      typeof saved.author.label === "string" && saved.author.label.trim() !== ""
        ? { id: saved.author.id, label: saved.author.label }
        : { id: saved.author.id },
    at: saved.at,
    body: saved.body,
    mentions: saved.mentions,
    edited: saved.edited,
    edited_at: saved.edited_at,
  };
  if (previous === undefined || !Array.isArray(previous.pages)) {
    return { pages: [{ items: [item], next_cursor: null }], pageParams: [undefined] };
  }
  // After a lost answer the timeline may have been loaded with it already.
  const cache = removeTimelineComment(previous, saved.id) ?? previous;
  const [head, ...rest] = cache.pages;
  if (head === undefined) {
    return { pages: [{ items: [item], next_cursor: null }], pageParams: cache.pageParams };
  }
  return {
    ...cache,
    pages: [{ ...head, items: [item, ...head.items] }, ...rest],
  };
}

/** Remove an optimistic comment from the cached timeline pages. */
export function removeTimelineComment(
  previous: TimelineCache | undefined,
  commentId: string,
): TimelineCache | undefined {
  if (previous === undefined || !Array.isArray(previous.pages)) {
    return previous;
  }
  const cache = previous;
  return {
    ...cache,
    pages: cache.pages.map((page) => ({
      ...page,
      items: page.items.filter((entry) => entry.id !== `comment:${commentId}`),
    })),
  };
}

/** Mark a deleted comment as a tombstone in the cached timeline pages. */
export function tombstoneTimelineComment(
  previous: TimelineCache | undefined,
  commentId: string,
): TimelineCache | undefined {
  if (previous === undefined || !Array.isArray(previous.pages)) {
    return previous;
  }
  return {
    ...previous,
    pages: previous.pages.map((page) => ({
      ...page,
      items: page.items.map((entry) =>
        entry.id === `comment:${commentId}` ? { ...entry, deleted: true, body: undefined } : entry,
      ),
    })),
  };
}

/** Whether the API error names a field the composer can show inline. */
export function composerFieldError(error: unknown): string | null {
  if (error instanceof ApiError && error.isValidation()) {
    const hit = error.fieldErrors.find(
      (entry) => entry.field === "body" || entry.field === "mentions",
    );
    if (hit !== undefined) return hit.message;
  }
  return null;
}
