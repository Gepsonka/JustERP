import {
  ApiError,
  metaKeys,
  resourceKeys,
  useSessionStore,
  useUiStore,
  type CustomField,
  type CustomFieldCreate,
  type CustomFieldPatch,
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
 */
export function useInvalidateEntity(entity: string): () => Promise<void> {
  const queryClient = useQueryClient();
  return () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: metaKeys.entity(entity) }),
      queryClient.invalidateQueries({ queryKey: resourceKeys.entity(entity) }),
    ]).then(() => undefined);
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
export function useCreateCustomField(entity: string) {
  const invalidate = useInvalidateEntity(entity);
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
export function useUpdateCustomField(entity: string) {
  const invalidate = useInvalidateEntity(entity);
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
export function useDeleteCustomField(entity: string) {
  const invalidate = useInvalidateEntity(entity);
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
