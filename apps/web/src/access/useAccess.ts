import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  accessKeys,
  ApiError,
  metaKeys,
  navigationKeys,
  useSessionStore,
  useUiStore,
  type AccessRole,
  type DocShare,
  type InspectorResult,
  type ModuleProfile,
  type RightsMatrix,
  type RoleProfile,
  type TenantMember,
  type UserPermission,
  type UserPermissionBulkResult,
} from "@justerp/engine";
import { getApi } from "../app/api.js";

function toastError(error: unknown, fallback: string): void {
  const pushToast = useUiStore.getState().pushToast;
  pushToast({
    variant: "error",
    title: error instanceof Error ? error.message : fallback,
  });
}

function toastSuccess(title: string): void {
  useUiStore.getState().pushToast({ variant: "success", title });
}

/** Gate every access query on sign-in; the backend stays the authority. */
function useTenantId(): string | null {
  return useSessionStore((state) => state.tenantId);
}

/** Tenant members for admin pickers (`GET /api/v1/access/users`). */
export function useTenantMembers(query: string) {
  const tenantId = useTenantId();
  return useQuery({
    queryKey: accessKeys.users(query),
    enabled: tenantId !== null,
    queryFn: async ({ signal }): Promise<TenantMember[]> =>
      (await getApi().listTenantMembers({ q: query, limit: 50, signal })).items,
  });
}

/** Every tenant role with member counts (`GET /api/v1/access/roles`). */
export function useAccessRoles() {
  const tenantId = useTenantId();
  return useQuery({
    queryKey: accessKeys.roles(),
    enabled: tenantId !== null,
    queryFn: ({ signal }): Promise<AccessRole[]> => getApi().listRoles({ signal }),
  });
}

/** Role/profile writes refresh roles, the matrix, and the sidebar. */
function invalidateAccess(queryClient: ReturnType<typeof useQueryClient>): void {
  void queryClient.invalidateQueries({ queryKey: accessKeys.roles() });
  void queryClient.invalidateQueries({ queryKey: accessKeys.roleProfiles() });
  void queryClient.invalidateQueries({ queryKey: accessKeys.moduleProfiles() });
  void queryClient.invalidateQueries({ queryKey: accessKeys.all });
  void queryClient.invalidateQueries({ queryKey: navigationKeys.all });
}

export function useCreateRole() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (input: {
      name: string;
      description?: string | null;
      desk_access?: boolean;
    }): Promise<AccessRole> => getApi().createRole(input),
    onSuccess: (role) => {
      invalidateAccess(queryClient);
      toastSuccess(`Role ${role.name} created.`);
    },
    onError: (error: unknown) => toastError(error, "Could not create the role."),
  });
}

export function useUpdateRole() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (input: {
      id: string;
      name?: string;
      description?: string | null;
      desk_access?: boolean;
    }): Promise<AccessRole> => getApi().updateRole(input.id, input),
    onSuccess: (role) => {
      invalidateAccess(queryClient);
      toastSuccess(`Role ${role.name} saved.`);
    },
    onError: (error: unknown) => toastError(error, "Could not save the role."),
  });
}

export function useDeleteRole() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: string): Promise<void> => getApi().deleteRole(id),
    onSuccess: () => {
      invalidateAccess(queryClient);
      toastSuccess("Role deleted.");
    },
    onError: (error: unknown) => toastError(error, "Could not delete the role."),
  });
}

/** Every role profile with roles and counts (`GET /api/v1/access/role-profiles`). */
export function useRoleProfiles() {
  const tenantId = useTenantId();
  return useQuery({
    queryKey: accessKeys.roleProfiles(),
    enabled: tenantId !== null,
    queryFn: ({ signal }): Promise<RoleProfile[]> => getApi().listRoleProfiles({ signal }),
  });
}

/** One role profile with members (for the editor detail). */
export function useRoleProfile(profileId: string) {
  const tenantId = useTenantId();
  return useQuery({
    queryKey: accessKeys.roleProfile(profileId),
    enabled: tenantId !== null && profileId !== "",
    queryFn: ({ signal }): Promise<RoleProfile> => getApi().getRoleProfile(profileId, { signal }),
  });
}

export function useCreateRoleProfile() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (input: {
      name: string;
      description?: string | null;
      roles?: string[];
    }): Promise<RoleProfile> => getApi().createRoleProfile(input),
    onSuccess: (profile) => {
      invalidateAccess(queryClient);
      toastSuccess(`Role profile ${profile.name} created.`);
    },
    onError: (error: unknown) => toastError(error, "Could not create the role profile."),
  });
}

export function useUpdateRoleProfile() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (input: {
      id: string;
      name?: string;
      description?: string | null;
      roles?: string[];
    }): Promise<RoleProfile> => getApi().updateRoleProfile(input.id, input),
    onSuccess: (profile) => {
      invalidateAccess(queryClient);
      toastSuccess(`Role profile ${profile.name} saved — members re-synced.`);
    },
    onError: (error: unknown) => toastError(error, "Could not save the role profile."),
  });
}

export function useDeleteRoleProfile() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: string): Promise<void> => getApi().deleteRoleProfile(id),
    onSuccess: () => {
      invalidateAccess(queryClient);
      toastSuccess("Role profile deleted.");
    },
    onError: (error: unknown) => toastError(error, "Could not delete the role profile."),
  });
}

export function useAssignRoleProfile(profileId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (userId: string): Promise<{ profile_id: string }> =>
      getApi().assignRoleProfile(profileId, userId),
    onSuccess: () => {
      invalidateAccess(queryClient);
      toastSuccess("Member assigned — their roles update on their next request.");
    },
    onError: (error: unknown) => toastError(error, "Could not assign that member."),
  });
}

export function useUnassignRoleProfile(profileId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (userId: string): Promise<void> =>
      getApi().unassignRoleProfile(profileId, userId),
    onSuccess: () => {
      invalidateAccess(queryClient);
      toastSuccess("Member unassigned.");
    },
    onError: (error: unknown) => toastError(error, "Could not unassign that member."),
  });
}

/** Every module profile (`GET /api/v1/access/module-profiles`). */
export function useModuleProfiles() {
  const tenantId = useTenantId();
  return useQuery({
    queryKey: accessKeys.moduleProfiles(),
    enabled: tenantId !== null,
    queryFn: ({ signal }): Promise<ModuleProfile[]> => getApi().listModuleProfiles({ signal }),
  });
}

/** One module profile with members (for the editor detail). */
export function useModuleProfile(profileId: string) {
  const tenantId = useTenantId();
  return useQuery({
    queryKey: accessKeys.moduleProfile(profileId),
    enabled: tenantId !== null && profileId !== "",
    queryFn: ({ signal }): Promise<ModuleProfile> =>
      getApi().getModuleProfile(profileId, { signal }),
  });
}

export function useCreateModuleProfile() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (input: {
      name: string;
      description?: string | null;
      blocked_modules?: string[];
    }): Promise<ModuleProfile> => getApi().createModuleProfile(input),
    onSuccess: (profile) => {
      invalidateAccess(queryClient);
      toastSuccess(`Module profile ${profile.name} created.`);
    },
    onError: (error: unknown) => toastError(error, "Could not create the module profile."),
  });
}

export function useUpdateModuleProfile() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (input: {
      id: string;
      name?: string;
      description?: string | null;
      blocked_modules?: string[];
    }): Promise<ModuleProfile> => getApi().updateModuleProfile(input.id, input),
    onSuccess: (profile) => {
      invalidateAccess(queryClient);
      toastSuccess(`Module profile ${profile.name} saved.`);
    },
    onError: (error: unknown) => toastError(error, "Could not save the module profile."),
  });
}

export function useDeleteModuleProfile() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: string): Promise<void> => getApi().deleteModuleProfile(id),
    onSuccess: () => {
      invalidateAccess(queryClient);
      toastSuccess("Module profile deleted.");
    },
    onError: (error: unknown) => toastError(error, "Could not delete the module profile."),
  });
}

export function useAssignModuleProfile(profileId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (userId: string): Promise<{ profile_id: string }> =>
      getApi().assignModuleProfile(profileId, userId),
    onSuccess: () => {
      invalidateAccess(queryClient);
      toastSuccess("Member assigned — blocks apply on their next request.");
    },
    onError: (error: unknown) => toastError(error, "Could not assign that member."),
  });
}

export function useUnassignModuleProfile(profileId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (userId: string): Promise<void> =>
      getApi().unassignModuleProfile(profileId, userId),
    onSuccess: () => {
      invalidateAccess(queryClient);
      toastSuccess("Member unassigned.");
    },
    onError: (error: unknown) => toastError(error, "Could not unassign that member."),
  });
}

/** A member's User Permissions (or every member's when `userId` is null). */
export function useUserPermissions(userId: string | null) {
  const tenantId = useTenantId();
  return useQuery({
    queryKey: accessKeys.userPermissions(userId),
    enabled: tenantId !== null,
    queryFn: ({ signal }): Promise<UserPermission[]> =>
      getApi().listUserPermissions(
        userId === null ? { signal } : { user_id: userId, signal },
      ),
  });
}

export function useCreateUserPermission() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (input: {
      user_id: string;
      entity_key: string;
      value: string;
      apply_to_all?: boolean;
      entities?: string[];
      is_default?: boolean;
    }): Promise<UserPermission> => getApi().createUserPermission(input),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: accessKeys.userPermissions(null) });
      toastSuccess("User Permission added — applies on their next request.");
    },
    onError: (error: unknown) => toastError(error, "Could not add that restriction."),
  });
}

export function useBulkUserPermissions() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (input: {
      user_ids: string[];
      entity_key: string;
      value: string;
      apply_to_all?: boolean;
      entities?: string[];
      is_default?: boolean;
    }): Promise<UserPermissionBulkResult> => getApi().bulkUserPermissions(input),
    onSuccess: (result) => {
      void queryClient.invalidateQueries({ queryKey: accessKeys.userPermissions(null) });
      toastSuccess(`Restriction applied to ${result.created + result.updated} members.`);
    },
    onError: (error: unknown) => toastError(error, "Could not apply that restriction."),
  });
}

export function useDeleteUserPermission() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: string): Promise<void> => getApi().deleteUserPermission(id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: accessKeys.userPermissions(null) });
      toastSuccess("User Permission removed.");
    },
    onError: (error: unknown) => toastError(error, "Could not remove that restriction."),
  });
}

/** One entity's rights matrix (module default vs tenant override). */
export function useRightsMatrix(entity: string) {
  const tenantId = useTenantId();
  return useQuery({
    queryKey: accessKeys.matrix(entity),
    enabled: tenantId !== null && entity !== "",
    queryFn: ({ signal }): Promise<RightsMatrix> => getApi().getRightsMatrix(entity, { signal }),
  });
}

/** Matrix saves refresh the matrix, metadata, and the sidebar. */
function invalidateMatrix(queryClient: ReturnType<typeof useQueryClient>, entity: string): void {
  void queryClient.invalidateQueries({ queryKey: accessKeys.matrix(entity) });
  void queryClient.invalidateQueries({ queryKey: metaKeys.all });
  void queryClient.invalidateQueries({ queryKey: navigationKeys.all });
}

export function useSaveMatrixCell(entity: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (input: {
      role: string;
      permlevel: number;
      if_owner: boolean;
      rights: Record<string, boolean>;
    }): Promise<{ reset: boolean; entity: string }> =>
      getApi().saveMatrixCell({ entity, ...input }),
    onSuccess: (result) => {
      invalidateMatrix(queryClient, entity);
      toastSuccess(
        result.reset
          ? "Cell matches the module default — override removed."
          : "Cell saved as a tenant override.",
      );
    },
    onError: (error: unknown) => {
      if (error instanceof ApiError && error.fieldErrors.length > 0) {
        const names = error.fieldErrors.map((item) => item.field).join(", ");
        useUiStore.getState().pushToast({
          variant: "error",
          title: `Above the module ceiling: ${names}. The module never granted these rights.`,
        });
        return;
      }
      toastError(error, "Could not save that cell.");
    },
  });
}

export function useResetMatrixCell(entity: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (input: {
      role: string;
      permlevel: number;
      if_owner: boolean;
    }): Promise<{ reset: boolean; entity: string }> =>
      getApi().resetMatrixCell({ entity, ...input }),
    onSuccess: () => {
      invalidateMatrix(queryClient, entity);
      toastSuccess("Cell reset to the module default.");
    },
    onError: (error: unknown) => toastError(error, "Could not reset that cell."),
  });
}

/** The permission inspector verdict (runs on demand, not on mount). */
export function useInspectPermission() {
  return useMutation({
    mutationFn: (input: {
      user_id: string;
      entity_key: string;
      right: string;
      document_id?: string;
    }): Promise<InspectorResult> => getApi().inspectPermission(input),
    onError: (error: unknown) => toastError(error, "Could not run the inspector."),
  });
}

/** One document's shares; 403 (no `share` right) resolves to null. */
export function useShareRight(entity: string, documentId: string | null) {
  const tenantId = useTenantId();
  return useQuery({
    queryKey: accessKeys.shareRight(entity, documentId ?? "new"),
    enabled: tenantId !== null && documentId !== null,
    retry: false,
    queryFn: async ({ signal }): Promise<boolean> => {
      try {
        await getApi().listShares(entity, documentId as string, { signal });
        return true;
      } catch (error) {
        if (error instanceof ApiError && error.isForbidden()) return false;
        throw error;
      }
    },
  });
}

/** One document's shares, for the Share dialog list. */
export function useShares(entity: string, documentId: string) {
  const tenantId = useTenantId();
  return useQuery({
    queryKey: accessKeys.shares(entity, documentId),
    enabled: tenantId !== null,
    queryFn: ({ signal }): Promise<DocShare[]> => getApi().listShares(entity, documentId, { signal }),
  });
}

export function useCreateShare(entity: string, documentId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (input: {
      shared_with_user_id?: string | null;
      can_write?: boolean;
      can_submit?: boolean;
      can_share?: boolean;
    }): Promise<DocShare> =>
      getApi().createShare({ entity_key: entity, document_id: documentId, ...input }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: accessKeys.shares(entity, documentId) });
      toastSuccess("Document shared.");
    },
    onError: (error: unknown) => toastError(error, "Could not share that document."),
  });
}

export function useDeleteShare(entity: string, documentId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (shareId: string): Promise<void> => getApi().deleteShare(shareId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: accessKeys.shares(entity, documentId) });
      toastSuccess("Share revoked.");
    },
    onError: (error: unknown) => toastError(error, "Could not revoke that share."),
  });
}
