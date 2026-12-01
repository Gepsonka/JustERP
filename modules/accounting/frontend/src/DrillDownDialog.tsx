import { useI18n } from "@justerp/engine";
import {
  Badge,
  Button,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@justerp/ui";
import { ChevronLeft, ChevronRight } from "lucide-react";
import { useEffect, useState, type JSX } from "react";
import { Link } from "react-router-dom";
import { formatStatementMoney, useDrillDown } from "./statements.js";

/** One statement line the drill-down opens on. */
export interface DrillDownTarget {
  accountId: string;
  accountName: string;
  /** Inclusive range of the statement column (null = open-ended). */
  from: string | null;
  to: string | null;
  /** The statement line amount, shown for comparison with the entry total. */
  amount: string;
  /** P&L and TB movement lines hide year-end closing journals. */
  excludeClosing: boolean;
}

export interface DrillDownDialogProps {
  target: DrillDownTarget | null;
  currency: string | null;
  onOpenChange: (open: boolean) => void;
}

const PAGE_SIZE = 25;

function voucherHref(entity: string | null, id: string | null): string | null {
  if (entity === null || id === null) return null;
  return `/app/${encodeURIComponent(entity)}/${encodeURIComponent(id)}`;
}

/**
 * Paged general-ledger entries behind one statement line, with the
 * voucher link back to the source document. Totals cover the whole
 * filtered set (not just the page), so the line can be checked exactly.
 */
export function DrillDownDialog({
  target,
  currency,
  onOpenChange,
}: DrillDownDialogProps): JSX.Element {
  const { t, language } = useI18n();
  const [offset, setOffset] = useState(0);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- pre-existing state sync from loaded data; deriving it during render changes when the draft resets
    setOffset(0);
  }, [target?.accountId, target?.from, target?.to]);
  const query = {
    account: target?.accountId ?? "",
    fromDate: target?.from ?? null,
    toDate: target?.to ?? null,
    limit: PAGE_SIZE,
    offset,
    excludeClosing: target?.excludeClosing ?? false,
  };
  const drill = useDrillDown(query, target !== null);
  const open = target !== null;
  const data = drill.data;
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[85vh] overflow-y-auto sm:max-w-4xl">
        <DialogHeader>
          <DialogTitle>
            {t("accounting.statements.drilldown_title", {
              account: target?.accountName ?? "",
            })}
          </DialogTitle>
          <DialogDescription>
            {target === null
              ? ""
              : t("accounting.statements.drilldown_range", {
                  from: target.from ?? t("accounting.statements.beginning"),
                  to: target.to ?? t("accounting.statements.today"),
                })}
          </DialogDescription>
        </DialogHeader>
        {drill.isPending ? (
          <p role="status">{t("accounting.statements.drilldown_loading")}</p>
        ) : null}
        {drill.isError ? <p role="alert">{t("accounting.statements.drilldown_error")}</p> : null}
        {data !== undefined ? (
          <div className="space-y-3">
            <div className="flex flex-wrap items-center gap-2 text-sm">
              <Badge variant="secondary">
                {t("accounting.statements.drilldown_total", { count: String(data.total) })}
              </Badge>
              <span className="text-muted-foreground">
                {t("accounting.statements.drilldown_entries_total", {
                  amount: formatStatementMoney(data.statement_amount, currency, language),
                })}
              </span>
              <span className="text-muted-foreground">
                {t("accounting.statements.drilldown_line_amount", {
                  amount: formatStatementMoney(target?.amount ?? "0", currency, language),
                })}
              </span>
            </div>
            {data.items.length === 0 ? (
              <p role="status">{t("accounting.statements.drilldown_empty")}</p>
            ) : (
              <div className="overflow-x-auto">
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>{t("accounting.statements.date")}</TableHead>
                      <TableHead>{t("accounting.statements.account")}</TableHead>
                      <TableHead className="text-end">{t("accounting.statements.debit")}</TableHead>
                      <TableHead className="text-end">
                        {t("accounting.statements.credit")}
                      </TableHead>
                      <TableHead>{t("accounting.statements.party")}</TableHead>
                      <TableHead>{t("accounting.statements.voucher")}</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {data.items.map((entry) => {
                      const href = voucherHref(entry.voucher.entity, entry.voucher.id);
                      return (
                        <TableRow key={entry.id}>
                          <TableCell className="whitespace-nowrap">{entry.posting_date}</TableCell>
                          <TableCell className="whitespace-nowrap">
                            <span className="font-mono text-xs text-muted-foreground">
                              {entry.account_code}
                            </span>{" "}
                            {entry.account_name}
                          </TableCell>
                          <TableCell className="text-end tabular-nums">
                            {formatStatementMoney(entry.debit, currency, language)}
                          </TableCell>
                          <TableCell className="text-end tabular-nums">
                            {formatStatementMoney(entry.credit, currency, language)}
                          </TableCell>
                          <TableCell>
                            {entry.party_type !== null && entry.party !== null
                              ? `${entry.party_type}: ${entry.party}`
                              : "—"}
                          </TableCell>
                          <TableCell>
                            {href !== null ? (
                              <Link className="underline underline-offset-2" to={href}>
                                {entry.voucher.name ?? entry.voucher.id}
                              </Link>
                            ) : (
                              (entry.remarks ?? "—")
                            )}
                          </TableCell>
                        </TableRow>
                      );
                    })}
                  </TableBody>
                </Table>
              </div>
            )}
            <div className="flex items-center justify-between gap-2">
              <span className="text-sm text-muted-foreground">
                {t("accounting.statements.drilldown_page", {
                  from: String(data.total === 0 ? 0 : data.offset + 1),
                  to: String(Math.min(data.offset + data.items.length, data.total)),
                  total: String(data.total),
                })}
              </span>
              <div className="flex gap-2">
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={offset === 0 || drill.isFetching}
                  onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
                >
                  <ChevronLeft aria-hidden className="size-4" />
                  {t("accounting.statements.previous")}
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={offset + PAGE_SIZE >= data.total || drill.isFetching}
                  onClick={() => setOffset(offset + PAGE_SIZE)}
                >
                  {t("accounting.statements.next")}
                  <ChevronRight aria-hidden className="size-4" />
                </Button>
              </div>
            </div>
          </div>
        ) : null}
      </DialogContent>
    </Dialog>
  );
}
