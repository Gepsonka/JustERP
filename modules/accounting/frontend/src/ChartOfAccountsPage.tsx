import { useState } from "react";
import type { JSX } from "react";
import { ChevronDown, ChevronRight, FolderTree, Landmark } from "lucide-react";
import { useI18n } from "@justerp/engine";
import { useAccountTree, type AccountNode } from "./accounts.js";

function AccountTreeNode({ node, depth }: { node: AccountNode; depth: number }): JSX.Element {
  const { t } = useI18n();
  const [open, setOpen] = useState(depth < 2);
  const hasChildren = node.children.length > 0;
  const Icon = hasChildren || node.account.is_group ? FolderTree : Landmark;
  return (
    <li>
      <div className="flex items-center gap-1 rounded-md px-2 py-1 hover:bg-accent/40">
        {hasChildren ? (
          <button
            type="button"
            onClick={() => setOpen((value) => !value)}
            aria-expanded={open}
            aria-label={open ? t("accounting.tree.collapse") : t("accounting.tree.expand")}
            className="rounded p-0.5 hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            {open ? (
              <ChevronDown aria-hidden className="size-4" />
            ) : (
              <ChevronRight aria-hidden className="size-4" />
            )}
          </button>
        ) : (
          <span className="w-5" aria-hidden />
        )}
        <Icon aria-hidden className="size-4 shrink-0 text-muted-foreground" />
        <span className="font-mono text-xs text-muted-foreground">{node.account.account_code}</span>
        <span className="min-w-0 flex-1 truncate text-sm font-medium">
          {node.account.account_name}
        </span>
        <span className="shrink-0 text-xs text-muted-foreground">{node.account.root_type}</span>
        {node.account.disabled && (
          <span className="shrink-0 rounded-full bg-muted px-2 py-0.5 text-xs text-muted-foreground">
            {t("accounting.account.disabled")}
          </span>
        )}
      </div>
      {hasChildren && open && (
        <ul className="ml-5 border-l border-border pl-2">
          {node.children.map((child) => (
            <AccountTreeNode key={child.account.id} node={child} depth={depth + 1} />
          ))}
        </ul>
      )}
    </li>
  );
}

/** Chart of Accounts tree (issue #59): the account hierarchy, root-first. */
export function ChartOfAccountsPage(): JSX.Element {
  const { t } = useI18n();
  const tree = useAccountTree();
  if (tree.isPending) return <p role="status">{t("accounting.chart.loading")}</p>;
  if (tree.isError || tree.data === undefined) {
    return <p role="alert">{t("accounting.chart.load_error")}</p>;
  }
  if (tree.data.length === 0) return <p role="status">{t("accounting.chart.empty")}</p>;
  return (
    <section aria-label={t("accounting.Account.label")}>
      <h1 className="mb-4 text-lg font-semibold">{t("accounting.Account.label")}</h1>
      <ul className="space-y-0.5">
        {tree.data.map((node) => (
          <AccountTreeNode key={node.account.id} node={node} depth={0} />
        ))}
      </ul>
    </section>
  );
}
