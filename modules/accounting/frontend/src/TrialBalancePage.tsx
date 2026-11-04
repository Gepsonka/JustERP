import type { JSX } from "react";
import { Scale } from "lucide-react";
import { useI18n } from "@justerp/engine";
import {
  Table,
  TableBody,
  TableCell,
  TableFooter,
  TableHead,
  TableHeader,
  TableRow,
} from "@justerp/ui";
import { useTrialBalance } from "./accounts.js";

/** Trial-balance table (issue #59): per-account legs with agreeing totals. */
export function TrialBalancePage(): JSX.Element {
  const { t } = useI18n();
  const trial = useTrialBalance();
  if (trial.isPending) return <p role="status">{t("accounting.trial_balance.loading")}</p>;
  if (trial.isError || trial.data === undefined) {
    return <p role="alert">{t("accounting.trial_balance.load_error")}</p>;
  }
  return (
    <section aria-label={t("accounting.trial_balance.title")}>
      <h1 className="mb-4 flex items-center gap-2 text-lg font-semibold">
        <Scale aria-hidden className="size-5" />
        {t("accounting.trial_balance.title")}
      </h1>
      {trial.data.rows.length === 0 ? (
        <p role="status">{t("accounting.trial_balance.empty")}</p>
      ) : (
        <Table>
          <TableHeader>
            <TableRow className="text-muted-foreground">
              <TableHead scope="col" className="pe-4 font-medium">
                {t("accounting.trial_balance.code")}
              </TableHead>
              <TableHead scope="col" className="pe-4 font-medium">
                {t("accounting.trial_balance.account")}
              </TableHead>
              <TableHead scope="col" className="pe-4 text-end font-medium">
                {t("accounting.trial_balance.debit")}
              </TableHead>
              <TableHead scope="col" className="text-end font-medium">
                {t("accounting.trial_balance.credit")}
              </TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {trial.data.rows.map((row) => (
              <TableRow key={row.account}>
                <TableCell className="pe-4 font-mono text-xs text-muted-foreground">
                  {row.account_code}
                </TableCell>
                <TableCell className="pe-4">{row.account_name}</TableCell>
                <TableCell className="pe-4 text-end tabular-nums">{row.debit}</TableCell>
                <TableCell className="text-end tabular-nums">{row.credit}</TableCell>
              </TableRow>
            ))}
          </TableBody>
          <TableFooter>
            <TableRow className="font-semibold">
              <TableCell className="pe-4" colSpan={2}>
                {t("accounting.trial_balance.total")}
              </TableCell>
              <TableCell className="pe-4 text-end tabular-nums">{trial.data.total_debit}</TableCell>
              <TableCell className="text-end tabular-nums">{trial.data.total_credit}</TableCell>
            </TableRow>
          </TableFooter>
        </Table>
      )}
    </section>
  );
}
