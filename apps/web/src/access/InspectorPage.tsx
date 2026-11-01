import { useState } from "react";
import type { FormEvent, JSX } from "react";
import { useI18n } from "@justerp/engine";
import {
  Badge,
  Button,
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
  Input,
  Label,
} from "@justerp/ui";
import { ScanSearch } from "lucide-react";
import { useNavigation } from "../engine/navigation.js";
import { UserPicker } from "./UserPicker.js";
import { ACCESS_RIGHTS } from "./matrix.js";
import { useInspectPermission, useTenantMembers } from "./useAccess.js";

/** Display label for an enforcement layer (API key falls back to itself). */
function useLayerLabel(): (layer: string) => string {
  const { t } = useI18n();
  return (layer: string): string => {
    switch (layer) {
      case "module_profile":
        return t("access.inspector.layer_module_profile");
      case "role_rights":
        return t("access.inspector.layer_role_rights");
      case "if_owner":
        return t("access.inspector.layer_if_owner");
      case "permlevel":
        return t("access.inspector.layer_permlevel");
      case "record_rules":
        return t("access.inspector.layer_record_rules");
      case "user_permissions":
        return t("access.inspector.layer_user_permissions");
      case "shares":
        return t("access.inspector.layer_shares");
      case "document_visibility":
        return t("access.inspector.layer_document_visibility");
      default:
        return layer;
    }
  };
}

function effectTone(effect: string): "default" | "secondary" | "destructive" {
  if (effect === "allow") return "default";
  if (effect === "deny") return "destructive";
  return "secondary";
}

/**
 * Permission inspector page (issue #92, slice 2): "Can user X do action Y
 * on document Z, and why?" Every enforcement layer reports allow, deny
 * or neutral with its reasoning, and the verdict names the decider.
 */
export function InspectorPage(): JSX.Element {
  const { t } = useI18n();
  const layerLabel = useLayerLabel();
  const navigation = useNavigation();
  const membersQuery = useTenantMembers("");
  const inspect = useInspectPermission();
  const [userId, setUserId] = useState("");
  const [entity, setEntity] = useState("");
  const [right, setRight] = useState("read");
  const [documentId, setDocumentId] = useState("");

  const entities = [
    ...new Set(
      (navigation.data?.entries ?? [])
        .map((entry) => /^\/app\/([^/]+)$/.exec(entry.path)?.[1])
        .filter((name): name is string => name !== undefined),
    ),
  ].sort();
  const members = membersQuery.data ?? [];
  const labelOf = new Map(members.map((member) => [member.id, member.label]));
  const result = inspect.data ?? null;

  async function onSubmit(event: FormEvent): Promise<void> {
    event.preventDefault();
    await inspect.mutateAsync({
      user_id: userId,
      entity_key: entity,
      right,
      document_id: documentId.trim() === "" ? undefined : documentId.trim(),
    });
  }

  const canRun = userId !== "" && entity !== "" && right !== "";

  return (
    <div className="flex flex-col gap-4">
      <Card>
        <CardHeader>
          <CardTitle>{t("access.inspector.title")}</CardTitle>
          <CardDescription>{t("access.inspector.description")}</CardDescription>
        </CardHeader>
        <CardContent>
          <form onSubmit={(event) => void onSubmit(event)} className="flex flex-col gap-4">
            <div className="grid gap-4 md:grid-cols-2">
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="inspector-user-id">{t("access.inspector.member_label")}</Label>
                <select
                  id="inspector-user-id"
                  className="h-11 rounded-md border border-input bg-background px-3 text-sm"
                  value={userId}
                  onChange={(event) => setUserId(event.target.value)}
                >
                  <option value="">{t("access.inspector.pick_member")}</option>
                  {members.map((member) => (
                    <option key={member.id} value={member.id}>
                      {member.label}
                    </option>
                  ))}
                </select>
              </div>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="inspector-entity">{t("access.inspector.entity_label")}</Label>
                <select
                  id="inspector-entity"
                  className="h-11 rounded-md border border-input bg-background px-3 text-sm"
                  value={entity}
                  onChange={(event) => setEntity(event.target.value)}
                >
                  <option value="">{t("access.inspector.pick_entity")}</option>
                  {entities.map((name) => (
                    <option key={name} value={name}>
                      {name}
                    </option>
                  ))}
                </select>
              </div>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="inspector-right">{t("access.inspector.right_label")}</Label>
                <select
                  id="inspector-right"
                  className="h-11 rounded-md border border-input bg-background px-3 text-sm"
                  value={right}
                  onChange={(event) => setRight(event.target.value)}
                >
                  {ACCESS_RIGHTS.map((name) => (
                    <option key={name} value={name}>
                      {name}
                    </option>
                  ))}
                </select>
              </div>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="inspector-document">{t("access.inspector.document_label")}</Label>
                <Input
                  id="inspector-document"
                  value={documentId}
                  onChange={(event) => setDocumentId(event.target.value)}
                  placeholder={t("access.inspector.document_placeholder")}
                  autoComplete="off"
                />
              </div>
            </div>
            <div>
              <Button type="submit" disabled={!canRun || inspect.isPending}>
                <ScanSearch className="size-4" aria-hidden="true" />
                {inspect.isPending
                  ? t("access.inspector.inspecting")
                  : t("access.inspector.inspect")}
              </Button>
            </div>
            {inspect.isError && (
              <p role="alert" className="text-sm text-destructive">
                {inspect.error instanceof Error
                  ? inspect.error.message
                  : t("access.inspector.inspect_failed")}
              </p>
            )}
          </form>
        </CardContent>
      </Card>

      {result !== null && (
        <Card aria-live="polite">
          <CardHeader>
            <CardTitle>
              {t("access.inspector.verdict_title", { allowed: result.allowed })}
            </CardTitle>
            <CardDescription>
              {t("access.inspector.verdict_description", {
                name: labelOf.get(result.user_id) ?? t("access.inspector.someone"),
                allowed: result.allowed,
                right: result.right,
                entity: result.entity_key,
                hasDocument: result.document_id !== null,
                shortId: result.document_id?.slice(0, 8) ?? "",
              })}
            </CardDescription>
          </CardHeader>
          <CardContent className="flex flex-col gap-2">
            {result.layers.map((layer) => (
              <section
                key={layer.layer}
                aria-label={layerLabel(layer.layer)}
                className="flex flex-col gap-1 rounded-lg border p-3"
              >
                <div className="flex flex-wrap items-center gap-2">
                  <h2 className="min-w-0 flex-1 text-sm font-semibold">
                    {layerLabel(layer.layer)}
                  </h2>
                  <Badge variant={effectTone(layer.effect)}>{layer.effect}</Badge>
                </div>
                <details className="text-xs text-muted-foreground">
                  <summary className="min-h-[44px] cursor-pointer py-2">
                    {t("access.inspector.layer_details")}
                  </summary>
                  <pre className="overflow-x-auto rounded-md bg-muted p-2">
                    {JSON.stringify(layer.detail, null, 2)}
                  </pre>
                </details>
              </section>
            ))}
          </CardContent>
        </Card>
      )}
      {result === null && !inspect.isPending && (
        <p className="text-sm text-muted-foreground">{t("access.inspector.no_verdict")}</p>
      )}
      <Card>
        <CardHeader>
          <CardTitle>{t("access.inspector.find_title")}</CardTitle>
          <CardDescription>{t("access.inspector.find_description")}</CardDescription>
        </CardHeader>
        <CardContent>
          <UserPicker
            id="inspector-search"
            label={t("access.inspector.search_label")}
            onPick={(member) => setUserId(member.id)}
          />
          {userId !== "" && (
            <p className="mt-2 text-sm text-muted-foreground">
              {t("access.inspector.selected", {
                name: labelOf.get(userId) ?? userId,
              })}
            </p>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
