import { useQuery } from "@tanstack/react-query";
import {
  fetchBalance,
  fetchTrialBalance,
  listAccounts,
  type AccountDocument,
} from "./accountingApi.js";

/** Chart cache keys (`/api/v1/resource/accounting.Account`). */
export const accountKeys = {
  all: ["accounting", "accounts"] as const,
  lists: () => [...accountKeys.all, "list"] as const,
  trial: (asOf?: string, fiscalYear?: string) =>
    [...accountKeys.all, "trial", asOf ?? "", fiscalYear ?? ""] as const,
  balance: (account: string) => [...accountKeys.all, "balance", account] as const,
};

/** One tree node: the account plus its nested children. */
export interface AccountNode {
  account: AccountDocument;
  children: AccountNode[];
}

/** Nest a flat account list into a forest of root-first trees. */
export function buildAccountTree(accounts: AccountDocument[]): AccountNode[] {
  const nodes = new Map<string, AccountNode>();
  for (const account of accounts) {
    nodes.set(account.id, { account, children: [] });
  }
  const roots: AccountNode[] = [];
  for (const node of nodes.values()) {
    const parentId = node.account.parent_account;
    const parent = parentId !== null ? nodes.get(parentId) : undefined;
    if (parent !== undefined && parent !== node) {
      parent.children.push(node);
    } else {
      roots.push(node);
    }
  }
  const byCode = (a: AccountNode, b: AccountNode): number =>
    a.account.account_code.localeCompare(b.account.account_code);
  for (const node of nodes.values()) {
    node.children.sort(byCode);
  }
  roots.sort(byCode);
  return roots;
}

/** Every chart account, paged through the generic list. */
async function fetchAllAccounts(): Promise<AccountDocument[]> {
  const all: AccountDocument[] = [];
  let cursor: string | null | undefined;
  do {
    const page = await listAccounts(cursor);
    all.push(...page.items);
    cursor = page.next_cursor;
  } while (cursor !== null);
  return all;
}

/** The whole chart, paged through the generic list. */
export function useAccounts(): ReturnType<typeof useQuery<AccountDocument[]>> {
  return useQuery({
    queryKey: accountKeys.lists(),
    queryFn: fetchAllAccounts,
  });
}

/**
 * The nested chart forest. One query on the same key as the list with
 * a `select` transform — never a second query with a constant key that
 * would go stale behind the list.
 */
export function useAccountTree(): ReturnType<typeof useQuery<AccountNode[]>> {
  return useQuery({
    queryKey: accountKeys.lists(),
    queryFn: fetchAllAccounts,
    select: (accounts) => buildAccountTree(accounts),
  });
}

/** Trial balance for the trial-balance table. */
export function useTrialBalance(options?: { asOf?: string; fiscalYear?: string }) {
  return useQuery({
    queryKey: accountKeys.trial(options?.asOf, options?.fiscalYear),
    queryFn: () => fetchTrialBalance(options),
  });
}

/** Net and subtree balances of one account. */
export function useAccountBalance(account: string | null) {
  return useQuery({
    queryKey: accountKeys.balance(account ?? ""),
    queryFn: () => fetchBalance(account as string),
    enabled: account !== null,
  });
}
