import type { ReactNode } from "react";
import { z } from "zod";
import { create } from "zustand";

/**
 * Per-tenant feature verdicts for `GET /api/v1/meta/features`
 * (`ARCHITECTURE.md` §9.12): every feature the build provides with this
 * tenant's availability. The shell gates optional controls on these —
 * a control whose feature is unavailable is hidden, never shown broken.
 */
export const featureStateSchema = z.object({
  id: z.string().min(1),
  available: z.boolean(),
  provider: z.string().nullable().optional(),
  reason: z.string().nullable().optional(),
});

export const featuresResponseSchema = z.object({
  features: z.array(featureStateSchema),
});

/** One feature's per-tenant verdict (mirrors the API shape). */
export interface FeatureState {
  id: string;
  available: boolean;
  provider?: string | null;
  reason?: string | null;
}

/** Every feature the build provides, with this tenant's verdicts. */
export interface FeaturesResponse {
  features: FeatureState[];
}

/**
 * Validate an unknown payload as a features response. A 200 with an
 * invalid shape is a backend bug and must surface, never silently gate
 * everything off.
 */
export function parseFeaturesResponse(payload: unknown): FeaturesResponse {
  const parsed = featuresResponseSchema.safeParse(payload);
  if (!parsed.success) {
    const first = parsed.error.issues[0];
    throw new Error(
      `Invalid features response${first !== undefined ? `: ${first.path.join(".")} — ${first.message}` : ""}`,
    );
  }
  return {
    features: parsed.data.features.map((row) => ({
      id: row.id,
      available: row.available,
      ...(row.provider === undefined ? {} : { provider: row.provider }),
      ...(row.reason === undefined ? {} : { reason: row.reason }),
    })),
  };
}

interface FeatureStoreState {
  /**
   * Ids available for this tenant, or `null` while the verdicts have not
   * loaded yet. `null` reads as "unknown", never as "everything off".
   */
  availableIds: string[] | null;
  setAvailableIds: (ids: string[]) => void;
  reset: () => void;
}

/**
 * Sync snapshot of the tenant's available features. The `useFeatures`
 * query in the shell writes it after every fetch; `useFeature` and
 * `<IfFeature>` read it without suspending or flashing.
 */
export const useFeatureStore = create<FeatureStoreState>()((set) => ({
  availableIds: null,
  setAvailableIds: (ids) => set({ availableIds: [...ids] }),
  reset: () => set({ availableIds: null }),
}));

/**
 * Gate one control on a feature id. While the verdicts load (or the
 * endpoint errors) `available` is `false` and `isLoading`/`isError`
 * tell the caller why — hidden, not broken, either way.
 */
export function useFeature(id: string): {
  available: boolean;
  isLoading: boolean;
} {
  const availableIds = useFeatureStore((state) => state.availableIds);
  if (availableIds === null) return { available: false, isLoading: true };
  return { available: availableIds.includes(id), isLoading: false };
}

/**
 * Render `children` only when feature `id` is available for this tenant.
 * Renders nothing while the verdicts load or the endpoint errors, so
 * dependent controls disappear instead of rendering broken.
 */
export function IfFeature({ id, children }: { id: string; children: ReactNode }): ReactNode {
  const { available } = useFeature(id);
  if (!available) return null;
  return children;
}
