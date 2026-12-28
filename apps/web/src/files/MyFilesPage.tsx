import { ApiError, formatDateTime, isAnswerMissing, MY_FILES_KEY, useI18n } from "@justerp/engine";
import { Button, buttonVariants, Skeleton, StatusBadge, toast, type StatusTone } from "@justerp/ui";
import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { Download, FolderDown, RotateCw } from "lucide-react";
import { useEffect, useRef, useState, type JSX } from "react";
import { Link } from "react-router-dom";
import { isSuspension } from "../engine/writeFailure.js";
import {
  downloadMyFile,
  listMyFiles,
  repeatMyFile,
  type FileState,
  type MyFile,
} from "./myFiles.js";

const POLL_MS = 5_000;
const TIME_ZONE = Intl.DateTimeFormat().resolvedOptions().timeZone;
const TONES: Record<FileState, StatusTone> = {
  waiting: "info",
  ready: "success",
  failed: "danger",
  expired: "neutral",
};

/** "My files": the person's finished exports, reports and prints, the newest first. */
export function MyFilesPage(): JSX.Element {
  const { t } = useI18n();
  const files = useInfiniteQuery({
    queryKey: MY_FILES_KEY,
    queryFn: ({ pageParam, signal }) => listMyFiles(pageParam, signal),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.next_cursor,
    // A file may have been made since, however short ago that was.
    refetchOnMount: "always",
    // Only while something is still being made.
    refetchInterval: ({ state }) =>
      state.data?.pages.some((page) => page.items.some((file) => file.state === "waiting"))
        ? POLL_MS
        : false,
  });
  const pages = files.data?.pages;
  const rows = pages?.flatMap((page) => page.items);
  const news = useNews(rows);
  const [firstOlder, setFirstOlder] = useState<string | null>(null);
  const loadOlder = async (): Promise<void> => {
    const shown = rows?.length ?? 0;
    const { data } = await files.fetchNextPage();
    // The button may be gone now; the person goes on with what is new.
    const next = data?.pages.flatMap((page) => page.items)[shown];
    if (next !== undefined) setFirstOlder(keyOf(next));
  };
  return (
    <div className="mx-auto flex w-full max-w-4xl flex-col gap-4">
      <div>
        <h1 className="flex items-center gap-2 text-2xl font-semibold">
          <FolderDown className="size-5" aria-hidden="true" />
          {t("files.title")}
        </h1>
        <p className="text-sm text-muted-foreground">{t("files.description")}</p>
      </div>
      <p aria-live="polite" className="sr-only">
        {news}
      </p>
      {files.error !== null ? (
        <div role="alert" className="flex flex-wrap items-center gap-3 text-sm text-destructive">
          <span>{t("files.load_failed")}</span>
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={files.isFetching}
            onClick={() => void files.refetch()}
          >
            {t("files.retry")}
          </Button>
        </div>
      ) : null}
      {pages?.some((page) => page.incomplete) ? (
        <p role="status" className="rounded-md border border-border bg-muted p-3 text-sm">
          {t("files.incomplete")}
        </p>
      ) : null}
      {rows === undefined ? (
        files.isPending ? (
          <Skeleton className="h-40 w-full" aria-label={t("files.loading")} role="status" />
        ) : null
      ) : rows.length === 0 ? (
        <p className="text-sm text-muted-foreground">{t("files.empty")}</p>
      ) : (
        <ul className="flex flex-col gap-3">
          {rows.map((file, index) => (
            <FileRow
              key={keyOf(file)}
              file={file}
              number={index + 1}
              focused={keyOf(file) === firstOlder}
            />
          ))}
        </ul>
      )}
      {files.hasNextPage ? (
        <Button
          type="button"
          variant="outline"
          className="self-center aria-disabled:opacity-50"
          aria-disabled={files.isFetchingNextPage}
          onClick={() => {
            if (!files.isFetchingNextPage) void loadOlder();
          }}
        >
          {t("files.older")}
        </Button>
      ) : null}
    </div>
  );
}

const keyOf = (file: MyFile): string => `${file.module}/${file.id}`;
const titleOf = (file: MyFile): string => file.name ?? file.record_type ?? file.kind;

/** What to say about files that were being made when the list was read before. */
function useNews(rows: MyFile[] | undefined): string {
  const { t } = useI18n();
  const [news, setNews] = useState("");
  const waiting = useRef(new Set<string>());
  useEffect(() => {
    if (rows === undefined) return;
    const ended = rows.filter((file) => waiting.current.has(keyOf(file)));
    const told = ended.flatMap((file) =>
      file.state === "ready" || file.state === "failed"
        ? [t(`files.now_${file.state}`, { name: titleOf(file) })]
        : [],
    );
    waiting.current = new Set(rows.filter((file) => file.state === "waiting").map(keyOf));
    if (told.length > 0) setNews(told.join(" "));
    // The same words a second time would not be spoken.
    else if (waiting.current.size > 0) setNews("");
  }, [rows, t]);
  return news;
}

function FileRow({
  file,
  number,
  focused,
}: {
  file: MyFile;
  number: number;
  focused: boolean;
}): JSX.Element {
  const { t, language } = useI18n();
  const queryClient = useQueryClient();
  const row = useRef<HTMLLIElement>(null);
  useEffect(() => {
    if (focused) row.current?.focus();
  }, [focused]);
  const refresh = (): Promise<void> => queryClient.invalidateQueries({ queryKey: MY_FILES_KEY });
  const download = useMutation({
    mutationFn: () => downloadMyFile(file),
    // It may have expired since the list was read.
    onError: () => void refresh(),
  });
  const repeat = useMutation({
    mutationFn: () => repeatMyFile(file),
    onSuccess: async () => {
      toast.success(t("files.repeated"));
      await refresh();
    },
    // Only the answer may be lost, and the new file be on its way.
    onError: () => void refresh(),
  });
  const when = (moment: string): string => formatDateTime(moment, language, "medium", TIME_ZONE);
  const title = titleOf(file);
  // Files can have the same title and minute; the visible text comes first for
  // people who control the page by voice.
  const named = (action: string): string =>
    t("files.action_name", { action, name: title, when: when(file.made_at), number });
  const page = file.state === "failed" && !file.repeatable && pageOf(file);
  const facts = [
    file.kind,
    file.name === null ? null : file.record_type,
    file.format?.toUpperCase() ?? null,
  ].filter((fact) => fact !== null && fact !== title);
  const error = download.error ?? repeat.error;
  // The app says itself that the company is suspended.
  const failure = isSuspension(error) ? null : error;
  const told = (caught: Error): string => {
    if (!(caught instanceof ApiError) || isAnswerMissing(caught)) {
      return t(caught === repeat.error ? "files.repeat_unanswered" : "files.request_failed");
    }
    const { status, details, message } = caught;
    // With a reason, the message says what became of the file.
    return status === 404 && details?.reason === undefined ? t("files.gone") : message;
  };
  return (
    <li
      ref={row}
      tabIndex={-1}
      className="flex flex-col gap-3 rounded-md border border-border p-4 text-sm md:flex-row md:items-center md:justify-between focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
    >
      <div className="flex min-w-0 flex-col gap-1">
        <div className="flex flex-wrap items-center gap-2">
          <span className="min-w-0 break-words font-medium">{title}</span>
          <StatusBadge tone={TONES[file.state]}>{t(`files.state.${file.state}`)}</StatusBadge>
        </div>
        {facts.length > 0 ? <span>{facts.join(" · ")}</span> : null}
        <span className="text-muted-foreground">
          {t("files.made", { when: when(file.made_at) })}
          {file.state === "ready" && file.available_until !== null
            ? ` · ${t("files.until", { when: when(file.available_until) })}`
            : null}
        </span>
        {file.note !== null ? <span className="break-words">{file.note}</span> : null}
        {file.problem !== null ? (
          <span className="break-words text-destructive">{file.problem}</span>
        ) : null}
        {failure !== null ? (
          <span role="alert" className="break-words text-destructive">
            {told(failure)}
          </span>
        ) : null}
      </div>
      <div className="flex shrink-0 flex-wrap gap-2">
        {file.state === "ready" ? (
          <Button
            type="button"
            variant="outline"
            className="aria-disabled:opacity-50"
            aria-disabled={download.isPending}
            aria-label={named(t("files.download"))}
            onClick={() => {
              if (download.isPending) return;
              repeat.reset();
              download.mutate();
            }}
          >
            <Download className="size-4" aria-hidden="true" />
            {t("files.download")}
          </Button>
        ) : null}
        {file.repeatable ? (
          <Button
            type="button"
            variant="ghost"
            className="aria-disabled:opacity-50"
            aria-disabled={repeat.isPending}
            aria-label={named(t("files.repeat"))}
            onClick={() => {
              if (repeat.isPending) return;
              download.reset();
              repeat.mutate();
            }}
          >
            <RotateCw className="size-4" aria-hidden="true" />
            {t("files.repeat")}
          </Button>
        ) : null}
        {page ? (
          <Link
            to={page.path}
            className={buttonVariants({ variant: "outline" })}
            aria-label={named(t(page.text))}
          >
            {t(page.text)}
          </Link>
        ) : null}
      </div>
    </li>
  );
}

/** Where a file can be made again that this page can't make itself. */
function pageOf(file: MyFile): { path: string; text: string } | null {
  if (file.entity_key === null) return null;
  const list = `/app/${file.entity_key}`;
  return file.document_id === null
    ? { path: list, text: "files.open_list" }
    : { path: `${list}/${file.document_id}`, text: "files.open_record" };
}
