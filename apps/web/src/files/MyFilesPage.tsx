import { ApiError, formatDateTime, useI18n } from "@justerp/engine";
import { Button, Skeleton, StatusBadge, toast, type StatusTone } from "@justerp/ui";
import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { Download, FolderDown, RotateCw } from "lucide-react";
import type { JSX } from "react";
import {
  downloadMyFile,
  listMyFiles,
  myFilesKey,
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
    queryKey: myFilesKey,
    queryFn: ({ pageParam, signal }) => listMyFiles(pageParam, signal),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.next_cursor,
    // Only while something is still being made.
    refetchInterval: ({ state }) =>
      state.data?.pages.some((page) => page.items.some((file) => file.state === "waiting"))
        ? POLL_MS
        : false,
  });
  const pages = files.data?.pages;
  const rows = pages?.flatMap((page) => page.items);
  return (
    <div className="mx-auto flex w-full max-w-4xl flex-col gap-4">
      <div>
        <h1 className="flex items-center gap-2 text-2xl font-semibold">
          <FolderDown className="size-5" aria-hidden="true" />
          {t("files.title")}
        </h1>
        <p className="text-sm text-muted-foreground">{t("files.description")}</p>
      </div>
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
          {rows.map((file) => (
            <FileRow key={`${file.module}/${file.id}`} file={file} />
          ))}
        </ul>
      )}
      {files.hasNextPage ? (
        <Button
          type="button"
          variant="outline"
          className="self-center"
          disabled={files.isFetchingNextPage}
          onClick={() => void files.fetchNextPage()}
        >
          {t("files.older")}
        </Button>
      ) : null}
    </div>
  );
}

function FileRow({ file }: { file: MyFile }): JSX.Element {
  const { t, language } = useI18n();
  const queryClient = useQueryClient();
  const refresh = (): Promise<void> => queryClient.invalidateQueries({ queryKey: myFilesKey });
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
  });
  const when = (moment: string): string => formatDateTime(moment, language, "medium", TIME_ZONE);
  const title = file.name ?? file.record_type ?? file.kind;
  const facts = [
    file.kind,
    file.name === null ? null : file.record_type,
    file.format?.toUpperCase() ?? null,
  ].filter((fact) => fact !== null && fact !== title);
  const failure = download.error ?? repeat.error;
  return (
    <li className="flex flex-col gap-3 rounded-md border border-border p-4 text-sm md:flex-row md:items-center md:justify-between">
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
        {file.problem !== null ? (
          <span className="break-words text-destructive">{file.problem}</span>
        ) : null}
        {failure !== null ? (
          <span role="alert" className="break-words text-destructive">
            {failure instanceof ApiError && failure.status === 404
              ? t("files.gone")
              : failure instanceof ApiError
                ? failure.message
                : t("files.request_failed")}
          </span>
        ) : null}
      </div>
      <div className="flex shrink-0 flex-wrap gap-2">
        {file.state === "ready" ? (
          <Button
            type="button"
            variant="outline"
            disabled={download.isPending}
            aria-label={t("files.download_name", { name: title })}
            onClick={() => {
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
            disabled={repeat.isPending}
            aria-label={t("files.repeat_name", { name: title })}
            onClick={() => {
              download.reset();
              repeat.mutate();
            }}
          >
            <RotateCw className="size-4" aria-hidden="true" />
            {t("files.repeat")}
          </Button>
        ) : null}
      </div>
    </li>
  );
}
