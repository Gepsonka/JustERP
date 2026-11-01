import { useQuery } from "@tanstack/react-query";
import {
  featureKeys,
  frontendRegistry,
  useFeatureStore,
  useSessionStore,
  type FeaturesResponse,
} from "@justerp/engine";
import { getApi } from "../app/api.js";

/**
 * Per-tenant feature verdicts from `GET /api/v1/meta/features`
 * (`ARCHITECTURE.md` §9.12). Gated on sign-in like the navigation hook.
 * On success the available ids land in the feature store (behind
 * `useFeature` / `<IfFeature>`) and the registry's feature filter
 * (hiding feature-gated routes, actions and navigation entries).
 *
 * Loading and error states never flash broken UI: the store starts
 * unknown (`null`), which reads as unavailable everywhere, so dependent
 * controls stay hidden until the verdicts arrive — and stay hidden when
 * the endpoint errors instead of rendering against a guess.
 */
export function useFeaturesQuery() {
  const tenantId = useSessionStore((state) => state.tenantId);
  return useQuery({
    queryKey: featureKeys.all,
    enabled: tenantId !== null,
    staleTime: 30_000,
    queryFn: async ({ signal }): Promise<FeaturesResponse> => {
      const response = await getApi().listFeatures({ signal });
      const available = response.features.filter((row) => row.available).map((row) => row.id);
      useFeatureStore.getState().setAvailableIds(available);
      frontendRegistry.setAvailableFeatures(available);
      return response;
    },
  });
}
