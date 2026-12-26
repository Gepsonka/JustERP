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
  useIsCompact,
  type StatusTone,
} from "@justerp/ui";
import { useInfiniteQuery, useMutation } from "@tanstack/react-query";
import { Download, History } from "lucide-react";
import type { JSX } from "react";
import { localText } from "./definition.js";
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
  const { t } = useI18n();
  const compact = useIsCompact();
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
      ) : compact ? (
        <ul className="flex flex-col gap-3">
          {rows.map((job) => (
            <JobCard key={job.id} job={job} onDownload={() => download.mutate(job.id)} />
          ))}
        </ul>
      ) : (
        <JobTable jobs={rows} onDownload={(job) => download.mutate(job.id)} />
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

interface JobProps {
  job: PrintJob;
  onDownload: () => void;
}

function useWhen(): (job: PrintJob) => string {
  const { language } = useI18n();
  return (job) => formatDateTime(job.created_at, language, "medium", TIME_ZONE);
}

function JobTable({
  jobs,
  onDownload,
}: {
  jobs: PrintJob[];
  onDownload: (job: PrintJob) => void;
}): JSX.Element {
  const { t, language } = useI18n();
  const when = useWhen();
  return (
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
        {jobs.map((job) => (
          <TableRow key={job.id}>
            <TableCell className="whitespace-nowrap">{when(job)}</TableCell>
            <TableCell>{job.requested_by}</TableCell>
            <TableCell>
              <span className="font-medium">{localText(job.template, language)}</span>
              <JobDocuments job={job} />
            </TableCell>
            <TableCell className="tabular-nums">{job.labels}</TableCell>
            <TableCell>
              {job.stock}
              <span className="block text-xs text-muted-foreground">{outputOf(job)}</span>
            </TableCell>
            <TableCell>
              <JobStatus job={job} />
            </TableCell>
            <TableCell>
              <JobDownload job={job} onDownload={() => onDownload(job)} />
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}

/** One print on a phone, with the download in reach. */
function JobCard({ job, onDownload }: JobProps): JSX.Element {
  const { t, language } = useI18n();
  const when = useWhen();
  return (
    <li className="flex flex-col gap-2 rounded-md border border-border p-4 text-sm">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0 break-words">
          <span className="font-medium">{localText(job.template, language)}</span>
          <JobDocuments job={job} />
        </div>
        <JobDownload job={job} onDownload={onDownload} />
      </div>
      <p>{[`${t("labels.jobs.labels")}: ${job.labels}`, job.stock, outputOf(job)].join(" · ")}</p>
      <p className="text-muted-foreground">{[when(job), job.requested_by].join(" · ")}</p>
      <div>
        <JobStatus job={job} />
      </div>
    </li>
  );
}

const outputOf = (job: PrintJob): string =>
  job.format === "zpl" ? `ZPL, ${job.dpi ?? 203} dpi` : "PDF";

function JobStatus({ job }: { job: PrintJob }): JSX.Element {
  const { t } = useI18n();
  return (
    <>
      <StatusBadge tone={TONES[job.status]}>{t(`labels.jobs.status.${job.status}`)}</StatusBadge>
      {job.error !== null ? (
        <span className="block text-xs text-destructive">
          {t(`labels.jobs.error.${job.error}`)}
        </span>
      ) : null}
    </>
  );
}

function JobDownload({ job, onDownload }: JobProps): JSX.Element | null {
  const { t, language } = useI18n();
  if (!job.own || job.status !== "done") return null;
  return (
    <Button
      type="button"
      variant="ghost"
      size="icon"
      aria-label={t("labels.jobs.download", { template: localText(job.template, language) })}
      onClick={onDownload}
    >
      <Download className="size-4" aria-hidden="true" />
    </Button>
  );
}

function JobDocuments({ job }: { job: PrintJob }): JSX.Element {
  const { t } = useI18n();
  const more = job.document_count - job.documents.length;
  const names = job.documents.map((document) => document.title);
  if (more > 0) names.push(t("labels.jobs.more_documents", { count: more }));
  return <span className="block text-xs text-muted-foreground">{names.join(", ")}</span>;
}
