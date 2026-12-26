import {
  accessKeys,
  useSessionStore,
  type IssuedServiceAccountSecret,
  type ServiceAccount,
  type ServiceAccountInput,
  type ServiceAccountRecordType,
} from "@justerp/engine";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { getApi } from "../app/api.js";

/** Service accounts, which administrators manage. */
export function useServiceAccounts() {
  const tenantId = useSessionStore((state) => state.tenantId);
  return useQuery({
    queryKey: accessKeys.serviceAccounts(),
    enabled: tenantId !== null,
    queryFn: ({ signal }): Promise<ServiceAccount[]> => getApi().listServiceAccounts({ signal }),
  });
}

/** What the caller may put into scopes. */
export function useServiceAccountRecordTypes() {
  const tenantId = useSessionStore((state) => state.tenantId);
  return useQuery({
    queryKey: accessKeys.serviceAccountRecordTypes(),
    enabled: tenantId !== null,
    queryFn: ({ signal }): Promise<ServiceAccountRecordType[]> =>
      getApi().listServiceAccountRecordTypes({ signal }),
  });
}

/** Every write refreshes the list, also after a refusal: somebody else may have changed it. */
function useRefreshing<Input, Result>(mutationFn: (input: Input) => Promise<Result>) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn,
    onSettled: () => queryClient.invalidateQueries({ queryKey: accessKeys.serviceAccounts() }),
  });
}

export function useSaveServiceAccount() {
  return useRefreshing(
    ({
      account,
      input,
    }: {
      account: ServiceAccount | null;
      input: Partial<ServiceAccountInput> & Pick<ServiceAccountInput, "name">;
    }) =>
      account === null
        ? getApi().createServiceAccount({ description: null, scopes: [], limits: [], ...input })
        : getApi().updateServiceAccount(account.id, { version: account.version, ...input }),
  );
}

export function useEnableServiceAccount() {
  return useRefreshing(({ account, enabled }: { account: ServiceAccount; enabled: boolean }) =>
    getApi().updateServiceAccount(account.id, { version: account.version, enabled }),
  );
}

export function useDeleteServiceAccount() {
  return useRefreshing((accountId: string) => getApi().deleteServiceAccount(accountId));
}

/** The answer holds the secret: the caller shows it once, nothing here keeps it. */
export function useIssueServiceAccountSecret(accountId: string) {
  return useRefreshing((overlapHours: number): Promise<IssuedServiceAccountSecret> =>
    getApi().issueServiceAccountSecret(accountId, { overlap_hours: overlapHours }),
  );
}

export function useRevokeServiceAccountSecret(accountId: string) {
  return useRefreshing((secretId: string) =>
    getApi().revokeServiceAccountSecret(accountId, secretId),
  );
}
