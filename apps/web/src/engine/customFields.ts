import {
  ApiError,
  metaKeys,
  resourceKeys,
  useI18n,
  useSessionStore,
  useUiStore,
  type CustomField,
  type CustomFieldCreate,
  type CustomFieldPatch,
  type CustomFieldValues,
} from "@justerp/engine";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { getApi } from "../app/api.js";

/** This tenant's custom fields for one entity, for the Customize dialog (#13). */
export function useCustomFields(entity: string) {
  const tenantId = useSessionStore((state) => state.tenantId);
  return useQuery({
    queryKey: [...metaKeys.entity(entity), "custom-fields"],
    enabled: tenantId !== null && entity !== "",
    staleTime: 30_000,
    queryFn: ({ signal }): Promise<CustomField[]> => {
      // eslint-disable-next-line @typescript-eslint/no-meaningless-void-operator -- marks the react-query signal as used: the client call takes none, as before
      void signal;
      return getApi().listCustomFields(entity);
    },
  });
}

/**
 * Refetch compiled metadata, views, and lists after a customization write,
 * so the new field appears at once in the form, columns, and filters (#13).
 * A field of a row type (`entity` is not the `document` on screen) shows in the
 * tables of every document that has such rows, so all metadata is asked again.
 */
export function useInvalidateEntity(entity: string, document = entity): () => Promise<void> {
  const queryClient = useQueryClient();
  return () =>
    Promise.all([
      queryClient.invalidateQueries({
        queryKey: document === entity ? metaKeys.entity(entity) : metaKeys.all,
      }),
      queryClient.invalidateQueries({ queryKey: resourceKeys.entity(document) }),
    ]).then(() => undefined);
}

function valuesKey(entity: string, name: string): readonly unknown[] {
  return [...metaKeys.entity(entity), "custom-field-values", name];
}

/** How often a running clearing is asked for its progress. */
const CLEARING_POLL_MS = 2_000;

/**
 * The values stored under a custom field name (#482): what a deactivation
 * leaves behind and what a new field of that name would find. Always asked
 * anew, and followed while they are being cleared. `null` asks nothing.
 */
export function useCustomFieldValues(entity: string, name: string | null) {
  return useQuery<CustomFieldValues>({
    queryKey: valuesKey(entity, name ?? ""),
    enabled: name !== null,
    staleTime: 0,
    gcTime: 0,
    refetchInterval: ({ state }) => (state.data?.clearing === true ? CLEARING_POLL_MS : false),
    queryFn: ({ signal }) => getApi().customFieldValues(entity, name ?? "", { signal }),
  });
}

/** Clear the values of a deactivated field, after the user confirmed their number (#482). */
export function useClearCustomFieldValues(entity: string) {
  const { t } = useI18n();
  const queryClient = useQueryClient();
  const pushToast = useUiStore((state) => state.pushToast);
  return useMutation({
    mutationFn: ({ name, records }: { name: string; records: number }) =>
      getApi().clearCustomFieldValues(entity, name, records),
    onSuccess: (values, { name }) => {
      if (values.records === 0) {
        pushToast({ title: t("custom.old_values.cleared_toast", { name }), variant: "success" });
      }
    },
    onError: (error: unknown) =>
      pushToast({ title: mutationErrorMessage(error), variant: "error" }),
    // Also after a refusal: the number may have changed.
    onSettled: (_data, _error, { name }) =>
      queryClient.invalidateQueries({ queryKey: valuesKey(entity, name) }),
  });
}

function mutationErrorMessage(error: unknown): string {
  if (error instanceof ApiError) return error.message;
  return error instanceof Error ? error.message : "Request failed.";
}

/**
 * Field validation failures render inline on the form (via the mutation
 * promise the dialog awaits), so only non-validation failures toast here.
 */
function notifyValidationSilent(
  error: unknown,
  pushToast: (toast: { title: string; variant: "error" }) => string,
): void {
  if (error instanceof ApiError && error.isValidation()) return;
  pushToast({ title: mutationErrorMessage(error), variant: "error" });
}

/** Create a custom field, then refresh the entity everywhere (#13). */
export function useCreateCustomField(entity: string, document = entity) {
  const invalidate = useInvalidateEntity(entity, document);
  const pushToast = useUiStore((state) => state.pushToast);
  return useMutation({
    mutationFn: (payload: CustomFieldCreate) => getApi().createCustomField(entity, payload),
    onSuccess: (field) =>
      invalidate().then(() =>
        pushToast({ title: `Field “${field.label}” added.`, variant: "success" }),
      ),
    onError: (error: unknown) => notifyValidationSilent(error, pushToast),
  });
}

/** Update a custom field's label, options, or flags (#13). */
export function useUpdateCustomField(entity: string, document = entity) {
  const invalidate = useInvalidateEntity(entity, document);
  const pushToast = useUiStore((state) => state.pushToast);
  return useMutation({
    mutationFn: ({ name, patch }: { name: string; patch: CustomFieldPatch }) =>
      getApi().updateCustomField(entity, name, patch),
    onSuccess: (field) =>
      invalidate().then(() =>
        pushToast({ title: `Field “${field.label}” updated.`, variant: "success" }),
      ),
    onError: (error: unknown) => notifyValidationSilent(error, pushToast),
  });
}

/** Deactivate a custom field; stored values stay in the JSONB (#13). */
export function useDeleteCustomField(entity: string, document = entity) {
  const invalidate = useInvalidateEntity(entity, document);
  const pushToast = useUiStore((state) => state.pushToast);
  return useMutation({
    mutationFn: (name: string) => getApi().deleteCustomField(entity, name),
    onSuccess: (_data, name) =>
      invalidate().then(() =>
        pushToast({ title: `Field “${name}” deactivated.`, variant: "success" }),
      ),
    onError: (error: unknown) =>
      pushToast({ title: mutationErrorMessage(error), variant: "error" }),
  });
}
