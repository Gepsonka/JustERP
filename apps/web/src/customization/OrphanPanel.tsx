import { useState } from "react";
import type { JSX } from "react";
import { Button, Input, Label } from "@justerp/ui";
import { useEntityMeta } from "../engine/metadata.js";
import {
  useDiscardCustomization,
  useOrphans,
  useRepointCustomization,
} from "../engine/customizations.js";

/**
 * Orphaned-customization warnings (issue #41): patches whose target
 * disappeared after a module upgrade. A tenant admin can discard them or
 * re-point them at a live target.
 */
export function OrphanPanel({ entity }: { entity: string }): JSX.Element {
  const { data: orphans = [], isLoading, isError } = useOrphans(entity);
  const metaQuery = useEntityMeta(entity);
  const discard = useDiscardCustomization(entity);
  const repoint = useRepointCustomization(entity);
  const [targets, setTargets] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);

  if (isLoading) {
    return <p className="text-sm text-muted-foreground">Checking for orphaned customizations…</p>;
  }
  if (isError) {
    return (
      <p role="alert" className="text-sm text-destructive">
        Could not load orphaned customizations.
      </p>
    );
  }
  if (orphans.length === 0) {
    return (
      <p className="text-sm text-muted-foreground">
        No orphaned customizations. Every patch still points at a live module target.
      </p>
    );
  }

  const liveTargets = Object.keys(metaQuery.data?.data?.views ?? {});
  const onError = (e: unknown): void =>
    setError(e instanceof Error ? e.message : "Request failed.");

  return (
    <div className="flex flex-col gap-3">
      <p className="text-sm text-muted-foreground">
        These {orphans.length === 1 ? "patch points" : "patches point"} at something a module
        upgrade removed. Discard {orphans.length === 1 ? "it" : "them"} or re-point{" "}
        {orphans.length === 1 ? "it" : "them"} at a live target.
      </p>
      {error !== null && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      <ul className="flex flex-col gap-3" aria-label="Orphaned customizations">
        {orphans.map((item) => (
          <li
            key={item.id}
            className="flex flex-col gap-2 rounded-md border border-destructive/40 bg-card p-3"
          >
            <p className="text-sm font-semibold">
              {item.kind} <code className="font-normal text-muted-foreground">{item.target}</code>
            </p>
            {item.orphan_reason !== null && (
              <p className="text-xs text-muted-foreground">{item.orphan_reason}</p>
            )}
            <div className="flex flex-col gap-1">
              <Label htmlFor={`repoint-${item.id}`}>Re-point at</Label>
              <div className="flex gap-2">
                <Input
                  id={`repoint-${item.id}`}
                  className="min-h-11"
                  list={`live-targets-${item.id}`}
                  defaultValue={targets[item.id] ?? item.target}
                  disabled={discard.isPending || repoint.isPending}
                  onChange={(event) =>
                    setTargets((prev) => ({ ...prev, [item.id]: event.target.value }))
                  }
                />
                <datalist id={`live-targets-${item.id}`}>
                  {liveTargets.map((key) => (
                    <option key={key} value={key} />
                  ))}
                </datalist>
                <Button
                  type="button"
                  size="sm"
                  className="min-h-11 shrink-0"
                  disabled={discard.isPending || repoint.isPending}
                  aria-label={`Re-point ${item.kind} ${item.target}`}
                  onClick={() =>
                    repoint.mutate(
                      { id: item.id, payload: { target: targets[item.id] ?? item.target } },
                      { onError },
                    )
                  }
                >
                  Re-point
                </Button>
              </div>
            </div>
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="min-h-11 self-start"
              disabled={discard.isPending || repoint.isPending}
              aria-label={`Discard ${item.kind} ${item.target}`}
              onClick={() => discard.mutate(item.id, { onError })}
            >
              Discard
            </Button>
          </li>
        ))}
      </ul>
    </div>
  );
}
