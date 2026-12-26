/** Who printed what and when; one's own finished files can be fetched again. */
import { formatDateTime, useI18n } from "@justerp/engine";
import {
  Button,
  Skeleton,
  StatusBadge,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
  type StatusTone,
} from "@justerp/ui";
import { useInfiniteQuery, useMutation } from "@tanstack/react-query";
import { Download, History } from "lucide-react";
import type { JSX } from "react";
import { downloadJob, labelKeys, listJobs, type PrintJob } from "./labelsApi.js";

const PAGE = 50;
const TIME_ZONE = Intl.DateTimeFormat().resolvedOptions().timeZone;
const TONES: Record<PrintJob["status"], StatusTone> = {
  queued: "neutral",
  rendering: "info",
  done: "success",
  failed: "danger",
};

export function JobsPage(): JSX.Element {
  const { t, language } = useI18n();
  const jobs = useInfiniteQuery({
    queryKey: labelKeys.jobs,
    queryFn: ({ pageParam }) => listJobs(pageParam),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (page) => (page.length < PAGE ? undefined : page.at(-1)?.created_at),
  });
  const download = useMutation({ mutationFn: downloadJob });
  const error = jobs.error ?? download.error;
  const rows = jobs.data?.pages.flat();
  return (
    <div className="flex flex-col gap-4 p-6">
      <h1 className="flex items-center gap-2 text-2xl font-semibold">
        <History className="size-5" aria-hidden="true" />
        {t("labels.jobs.title")}
      </h1>
      {error !== null ? (
        <p role="alert" className="text-sm text-destructive">
          {error.message}
        </p>
      ) : null}
      {rows === undefined ? (
        jobs.error === null ? (
          <Skeleton className="h-40 w-full" />
        ) : null
      ) : rows.length === 0 ? (
        <p className="text-sm text-muted-foreground">{t("labels.jobs.empty")}</p>
      ) : (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>{t("labels.jobs.when")}</TableHead>
              <TableHead>{t("labels.jobs.who")}</TableHead>
              <TableHead>{t("labels.jobs.what")}</TableHead>
              <TableHead>{t("labels.jobs.labels")}</TableHead>
              <TableHead>{t("labels.jobs.stock")}</TableHead>
              <TableHead>{t("labels.jobs.status")}</TableHead>
              <TableHead>
                <span className="sr-only">{t("labels.print.download")}</span>
              </TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {rows.map((job) => (
              <TableRow key={job.id}>
                <TableCell className="whitespace-nowrap">
                  {formatDateTime(job.created_at, language, "medium", TIME_ZONE)}
                </TableCell>
                <TableCell>{job.requested_by}</TableCell>
                <TableCell>
                  <span className="font-medium">{job.template}</span>
                  <JobDocuments job={job} />
                </TableCell>
                <TableCell className="tabular-nums">{job.labels}</TableCell>
                <TableCell>
                  {job.stock}
                  <span className="block text-xs text-muted-foreground">
                    {job.format === "zpl" ? `ZPL, ${job.dpi ?? 203} dpi` : "PDF"}
                  </span>
                </TableCell>
                <TableCell>
                  <StatusBadge tone={TONES[job.status]}>
                    {t(`labels.jobs.status.${job.status}`)}
                  </StatusBadge>
                  {job.error !== null ? (
                    <span className="block text-xs text-destructive">
                      {t(`labels.jobs.error.${job.error}`)}
                    </span>
                  ) : null}
                </TableCell>
                <TableCell>
                  {job.own && job.status === "done" ? (
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon"
                      aria-label={t("labels.jobs.download", { template: job.template })}
                      onClick={() => download.mutate(job.id)}
                    >
                      <Download className="size-4" aria-hidden="true" />
                    </Button>
                  ) : null}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      )}
      {jobs.hasNextPage ? (
        <Button
          type="button"
          variant="outline"
          className="self-center"
          disabled={jobs.isFetchingNextPage}
          onClick={() => void jobs.fetchNextPage()}
        >
          {t("labels.jobs.more")}
        </Button>
      ) : null}
    </div>
  );
}

function JobDocuments({ job }: { job: PrintJob }): JSX.Element {
  const { t } = useI18n();
  const more = job.document_count - job.documents.length;
  const names = job.documents.map((document) => document.title);
  if (more > 0) names.push(t("labels.jobs.more_documents", { count: more }));
  return <span className="block text-xs text-muted-foreground">{names.join(", ")}</span>;
}
