import { useState } from "react";
import type { JSX } from "react";
import type { TenantMember } from "@justerp/engine";
import { Button, Input, Label } from "@justerp/ui";
import { useTenantMembers } from "./useAccess.js";

/**
 * Tenant member picker (issue #92, slice 2): a labelled search input over
 * `GET /api/v1/access/users` with an explicit option list — no free-text
 * ids, so only real members can be picked. Used by the profile editors,
 * the User Permission manager, the inspector and the Share dialog.
 */
export function UserPicker({
  id,
  label,
  onPick,
  excludeIds = [],
  disabled = false,
}: {
  id: string;
  label: string;
  onPick: (member: TenantMember) => void;
  excludeIds?: string[];
  disabled?: boolean;
}): JSX.Element {
  const [query, setQuery] = useState("");
  const membersQuery = useTenantMembers(query);
  const options = (membersQuery.data ?? []).filter((member) => !excludeIds.includes(member.id));

  return (
    <div className="flex flex-col gap-1.5">
      <Label htmlFor={id}>{label}</Label>
      <Input
        id={id}
        value={query}
        disabled={disabled}
        onChange={(event) => setQuery(event.target.value)}
        placeholder="Search members…"
        autoComplete="off"
      />
      <div aria-live="polite">
        {membersQuery.isPending && (
          <p role="status" className="text-xs text-muted-foreground">
            Searching members…
          </p>
        )}
        {membersQuery.isError && (
          <p role="alert" className="text-xs text-destructive">
            Could not search members.
          </p>
        )}
      </div>
      {options.length > 0 && (
        <ul
          aria-label={`${label} options`}
          className="flex max-h-48 flex-col gap-1 overflow-y-auto"
        >
          {options.slice(0, 8).map((member) => (
            <li key={member.id}>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="w-full justify-start"
                disabled={disabled}
                onClick={() => {
                  onPick(member);
                  setQuery("");
                }}
                aria-label={`Pick ${member.label}`}
              >
                <span className="min-w-0 flex-1 truncate text-left">{member.label}</span>
                {member.roles.length > 0 && (
                  <span className="shrink-0 text-xs text-muted-foreground">
                    {member.roles.slice(0, 2).join(", ")}
                  </span>
                )}
              </Button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
