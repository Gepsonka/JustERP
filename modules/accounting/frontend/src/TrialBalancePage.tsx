import type { JSX } from "react";
import { Scale } from "lucide-react";
import { useI18n } from "@justerp/engine";
import { useTrialBalance } from "./accounts.js";

/** Trial-balance table (issue #59): per-account legs with agreeing totals. */
export function TrialBalancePage(): JSX.Element {
  const { t } = useI18n();
  const trial = useTrialBalance();
  if (trial.isPending) return <p role="status">Loading trial balance…</p>;
  if (trial.isError || trial.data === undefined) {
    return <p role="alert">Could not load the trial balance.</p>;
  }
  return (
    <section aria-label={t("accounting.trial_balance.title")}>
      <h1 className="mb-4 flex items-center gap-2 text-lg font-semibold">
        <Scale aria-hidden className="size-5" />
        {t("accounting.trial_balance.title")}
      </h1>
      {trial.data.rows.length === 0 ? (
        <p role="status">No postings yet.</p>
      ) : (
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-border text-left text-muted-foreground">
              <th scope="col" className="py-2 pr-4 font-medium">
                Code
              </th>
              <th scope="col" className="py-2 pr-4 font-medium">
                Account
              </th>
              <th scope="col" className="py-2 pr-4 text-right font-medium">
                Debit
              </th>
              <th scope="col" className="py-2 text-right font-medium">
                Credit
              </th>
            </tr>
          </thead>
          <tbody>
            {trial.data.rows.map((row) => (
              <tr key={row.account} className="border-b border-border/60">
                <td className="py-1.5 pr-4 font-mono text-xs text-muted-foreground">
                  {row.account_code}
                </td>
                <td className="py-1.5 pr-4">{row.account_name}</td>
                <td className="py-1.5 pr-4 text-right tabular-nums">{row.debit}</td>
                <td className="py-1.5 text-right tabular-nums">{row.credit}</td>
              </tr>
            ))}
          </tbody>
          <tfoot>
            <tr className="font-semibold">
              <td className="py-2 pr-4" colSpan={2}>
                Total
              </td>
              <td className="py-2 pr-4 text-right tabular-nums">{trial.data.total_debit}</td>
              <td className="py-2 text-right tabular-nums">{trial.data.total_credit}</td>
            </tr>
          </tfoot>
        </table>
      )}
    </section>
  );
}
