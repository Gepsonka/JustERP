import { useState } from "react";
import type { FormEvent, JSX } from "react";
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

const LAYER_LABELS: Record<string, string> = {
  module_profile: "Module profile",
  role_rights: "Role rights",
  if_owner: "If owner",
  permlevel: "Permission level",
  record_rules: "Record rules",
  user_permissions: "User Permissions",
  shares: "Shares",
  document_visibility: "Document visibility",
};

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
          <CardTitle>Permission inspector</CardTitle>
          <CardDescription>
            Pick a member, an entity, a right and optionally a document. Only tenant admins may
            inspect, and only members of their own tenant.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <form onSubmit={(event) => void onSubmit(event)} className="flex flex-col gap-4">
            <div className="grid gap-4 md:grid-cols-2">
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="inspector-user-id">Member</Label>
                <select
                  id="inspector-user-id"
                  className="h-11 rounded-md border border-input bg-background px-3 text-sm"
                  value={userId}
                  onChange={(event) => setUserId(event.target.value)}
                >
                  <option value="">Pick a member…</option>
                  {members.map((member) => (
                    <option key={member.id} value={member.id}>
                      {member.label}
                    </option>
                  ))}
                </select>
              </div>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="inspector-entity">Entity</Label>
                <select
                  id="inspector-entity"
                  className="h-11 rounded-md border border-input bg-background px-3 text-sm"
                  value={entity}
                  onChange={(event) => setEntity(event.target.value)}
                >
                  <option value="">Pick an entity…</option>
                  {entities.map((name) => (
                    <option key={name} value={name}>
                      {name}
                    </option>
                  ))}
                </select>
              </div>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="inspector-right">Right</Label>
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
                <Label htmlFor="inspector-document">Document id (optional)</Label>
                <Input
                  id="inspector-document"
                  value={documentId}
                  onChange={(event) => setDocumentId(event.target.value)}
                  placeholder="Document UUID for a row-level verdict"
                  autoComplete="off"
                />
              </div>
            </div>
            <div>
              <Button type="submit" disabled={!canRun || inspect.isPending}>
                <ScanSearch className="size-4" aria-hidden="true" />
                {inspect.isPending ? "Inspecting…" : "Inspect"}
              </Button>
            </div>
            {inspect.isError && (
              <p role="alert" className="text-sm text-destructive">
                {inspect.error instanceof Error ? inspect.error.message : "Inspection failed."}
              </p>
            )}
          </form>
        </CardContent>
      </Card>

      {result !== null && (
        <Card aria-live="polite">
          <CardHeader>
            <CardTitle>Verdict: {result.allowed ? "allowed" : "denied"}</CardTitle>
            <CardDescription>
              {labelOf.get(result.user_id) ?? "Someone"} {result.allowed ? "may" : "may not"}{" "}
              {result.right} {result.entity_key}
              {result.document_id !== null && (
                <>
                  {" "}
                  document <code className="font-mono">{result.document_id.slice(0, 8)}…</code>
                </>
              )}
            </CardDescription>
          </CardHeader>
          <CardContent className="flex flex-col gap-2">
            {result.layers.map((layer) => (
              <section
                key={layer.layer}
                aria-label={LAYER_LABELS[layer.layer] ?? layer.layer}
                className="flex flex-col gap-1 rounded-lg border p-3"
              >
                <div className="flex flex-wrap items-center gap-2">
                  <h2 className="min-w-0 flex-1 text-sm font-semibold">
                    {LAYER_LABELS[layer.layer] ?? layer.layer}
                  </h2>
                  <Badge variant={effectTone(layer.effect)}>{layer.effect}</Badge>
                </div>
                <details className="text-xs text-muted-foreground">
                  <summary className="min-h-[44px] cursor-pointer py-2">Layer details</summary>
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
        <p className="text-sm text-muted-foreground">
          No verdict yet — searching members uses the box below, inspect runs above.
        </p>
      )}
      <Card>
        <CardHeader>
          <CardTitle>Find a member</CardTitle>
          <CardDescription>
            Search display names, then copy the pick into the inspector form.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <UserPicker
            id="inspector-search"
            label="Search members"
            onPick={(member) => setUserId(member.id)}
          />
          {userId !== "" && (
            <p className="mt-2 text-sm text-muted-foreground">
              Selected: {labelOf.get(userId) ?? userId}
            </p>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
