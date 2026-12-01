import {
  ApiError,
  metaKeys,
  useI18n,
  useSessionStore,
  useUiStore,
  type CustomizationItem,
  type CustomizationPreview,
  type PropertyOverride,
  type PropertyOverrideCreate,
  type ViewPatch,
  type ViewPatchCreate,
  type ViewPatchUpdate,
} from "@justerp/engine";
import { useMutation, useQuery } from "@tanstack/react-query";
import { getApi } from "../app/api.js";
import { useInvalidateEntity } from "./customFields.js";

/** This tenant's customization rows in entity scope, for the field manager (#41). */
export function useCustomizations(entity: string, kind?: string) {
  const tenantId = useSessionStore((state) => state.tenantId);
  return useQuery({
    queryKey:
      kind === undefined
        ? [...metaKeys.entity(entity), "customizations"]
        : [...metaKeys.entity(entity), "customizations", kind],
    enabled: tenantId !== null && entity !== "",
    staleTime: 30_000,
    queryFn: (): Promise<CustomizationItem[]> => getApi().listCustomizations(entity, kind),
  });
}

/** The tenant's patch for one view (`null` when the view is default, #41). */
export function useViewPatch(entity: string, view: string) {
  const customizations = useCustomizations(entity, "view_patch");
  const short = view.includes(".") ? view.split(".").slice(-1)[0] : view;
  const patch =
    customizations.data?.find((item) => {
      const target = item.target;
      const itemShort = target.includes(".") ? target.split(".").slice(-1)[0] : target;
      return itemShort === short || target === view;
    }) ?? null;
  return { ...customizations, patch };
}

function mutationErrorMessage(error: unknown, t: (key: string) => string): string {
  if (error instanceof ApiError) return error.message;
  return error instanceof Error && error.message !== ""
    ? error.message
    : t("custom.fields.request_failed");
}

function notifyValidationSilent(
  error: unknown,
  pushToast: (toast: { title: string; variant: "error" }) => string,
  t: (key: string) => string,
): void {
  if (error instanceof ApiError && error.isValidation()) return;
  pushToast({ title: mutationErrorMessage(error, t), variant: "error" });
}

/** Save the tenant's patch for one view, then refresh the entity (#41). */
export function useCreateViewPatch(entity: string) {
  const invalidate = useInvalidateEntity(entity);
  const { t } = useI18n();
  const pushToast = useUiStore((state) => state.pushToast);
  return useMutation({
    mutationFn: (payload: ViewPatchCreate) => getApi().createViewPatch(entity, payload),
    onSuccess: (patch: ViewPatch) =>
      invalidate().then(() =>
        pushToast({ title: t("custom.layout.saved", { view: patch.view }), variant: "success" }),
      ),
    onError: (error: unknown) => notifyValidationSilent(error, pushToast, t),
  });
}

/** Replace the tenant's patch for one view, then refresh (#41). */
export function useUpdateViewPatch(entity: string) {
  const invalidate = useInvalidateEntity(entity);
  const { t } = useI18n();
  const pushToast = useUiStore((state) => state.pushToast);
  return useMutation({
    mutationFn: ({ view, payload }: { view: string; payload: ViewPatchUpdate }) =>
      getApi().updateViewPatch(entity, view, payload),
    onSuccess: (patch: ViewPatch) =>
      invalidate().then(() =>
        pushToast({ title: t("custom.layout.saved", { view: patch.view }), variant: "success" }),
      ),
    onError: (error: unknown) => notifyValidationSilent(error, pushToast, t),
  });
}

/** Reset a view to default (delete the tenant's patches for it, #41). */
export function useDeleteViewPatch(entity: string) {
  const invalidate = useInvalidateEntity(entity);
  const { t } = useI18n();
  const pushToast = useUiStore((state) => state.pushToast);
  return useMutation({
    mutationFn: (view: string) => getApi().deleteViewPatch(entity, view),
    onSuccess: (_data, view) =>
      invalidate().then(() =>
        pushToast({ title: t("custom.layout.reset_done", { view }), variant: "success" }),
      ),
    onError: (error: unknown) =>
      pushToast({ title: mutationErrorMessage(error, t), variant: "error" }),
  });
}

/** Override one property of a module-defined field, then refresh (#41). */
export function useCreatePropertyOverride(entity: string) {
  const invalidate = useInvalidateEntity(entity);
  const { t } = useI18n();
  const pushToast = useUiStore((state) => state.pushToast);
  return useMutation({
    mutationFn: (payload: PropertyOverrideCreate) =>
      getApi().createPropertyOverride(entity, payload),
    onSuccess: (override: PropertyOverride) =>
      invalidate().then(() =>
        pushToast({
          title: t("custom.fields.overridden_toast", {
            field: override.field,
            property: override.property,
          }),
          variant: "success",
        }),
      ),
    onError: (error: unknown) => notifyValidationSilent(error, pushToast, t),
  });
}

/** Change an existing property override, then refresh (#41). */
export function useUpdatePropertyOverride(entity: string) {
  const invalidate = useInvalidateEntity(entity);
  const { t } = useI18n();
  const pushToast = useUiStore((state) => state.pushToast);
  return useMutation({
    mutationFn: ({ field, property, value }: { field: string; property: string; value: unknown }) =>
      getApi().updatePropertyOverride(entity, field, property, value),
    onSuccess: (override: PropertyOverride) =>
      invalidate().then(() =>
        pushToast({
          title: t("custom.fields.updated_toast", {
            field: override.field,
            property: override.property,
          }),
          variant: "success",
        }),
      ),
    onError: (error: unknown) => notifyValidationSilent(error, pushToast, t),
  });
}

/** Remove a property override (the module default applies again, #41). */
export function useDeletePropertyOverride(entity: string) {
  const invalidate = useInvalidateEntity(entity);
  const { t } = useI18n();
  const pushToast = useUiStore((state) => state.pushToast);
  return useMutation({
    mutationFn: ({ field, property }: { field: string; property: string }) =>
      getApi().deletePropertyOverride(entity, field, property),
    onSuccess: (_data, variables) =>
      invalidate().then(() =>
        pushToast({
          title: t("custom.fields.removed_toast", { field: variables.field }),
          variant: "success",
        }),
      ),
    onError: (error: unknown) =>
      pushToast({ title: mutationErrorMessage(error, t), variant: "error" }),
  });
}

/** Dry-run a patch or override (nothing is persisted, #41). */
export function usePreviewCustomization(entity: string) {
  return useMutation({
    mutationFn: (payload: Record<string, unknown>): Promise<CustomizationPreview> =>
      getApi().previewCustomization(entity, payload),
  });
}

/** Orphaned customizations whose target a module upgrade removed (#41). */
export function useOrphans(entity: string) {
  const tenantId = useSessionStore((state) => state.tenantId);
  return useQuery({
    queryKey: [...metaKeys.entity(entity), "orphans"],
    enabled: tenantId !== null && entity !== "",
    staleTime: 30_000,
    queryFn: (): Promise<CustomizationItem[]> => getApi().listOrphans(entity),
  });
}

/** Discard one customization row, then refresh (#41). */
export function useDiscardCustomization(entity: string) {
  const invalidate = useInvalidateEntity(entity);
  const { t } = useI18n();
  const pushToast = useUiStore((state) => state.pushToast);
  return useMutation({
    mutationFn: (id: string) => getApi().discardCustomization(entity, id),
    onSuccess: () =>
      invalidate().then(() =>
        pushToast({ title: t("custom.orphans.discarded"), variant: "success" }),
      ),
    onError: (error: unknown) =>
      pushToast({ title: mutationErrorMessage(error, t), variant: "error" }),
  });
}

/** Re-point an orphaned customization at a live target, then refresh (#41). */
export function useRepointCustomization(entity: string) {
  const invalidate = useInvalidateEntity(entity);
  const { t } = useI18n();
  const pushToast = useUiStore((state) => state.pushToast);
  return useMutation({
    mutationFn: ({ id, payload }: { id: string; payload: { target?: string; field?: string } }) =>
      getApi().repointCustomization(entity, id, payload),
    onSuccess: () =>
      invalidate().then(() =>
        pushToast({ title: t("custom.orphans.repointed"), variant: "success" }),
      ),
    onError: (error: unknown) => notifyValidationSilent(error, pushToast, t),
  });
}
