/**
 * Workflow designer (issue #44, `ARCHITECTURE.md` §§ 16, 17.6): form-based
 * editor for an entity's approval flow, served to Tenant Admins at
 * `/app/admin/workflows/:entity`.
 *
 * States and transitions edit as plain rows (name, docstatus, roles,
 * condition, comment flag); Save PUTs the tenant replacement (the server
 * validates the schema, the ceiling and field references), Reset deletes
 * it back to the module default, and Preview dry-runs the ceiling. The
 * read-only diagram is a small inline SVG of states and transitions —
 * no extra dependency. Layout is single-column and wraps at 375px; both
 * themes come from tokens (no literal colors).
 */
import {
  useI18n,
  useIsTenantAdmin,
  type WorkflowDefinition,
  type WorkflowResponse,
  type WorkflowState,
  type WorkflowTransition,
} from "@justerp/engine";
import {
  Button,
  Card,
  CardContent,
  CardHeader,
  CardTitle,
  Checkbox,
  Input,
  Label,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  Skeleton,
  Textarea,
} from "@justerp/ui";
import { ArrowLeft, GitBranch, Plus, RotateCcw, Trash2 } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type JSX } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { getApi } from "../app/api.js";

interface EditableState extends WorkflowState {
  edit_roles_text: string;
  /** Nobody edits here: only steps move the document on (`edit_roles: []`). */
  edit_locked: boolean;
  read_only_text: string;
  sla_text: string;
}

interface EditableTransition extends WorkflowTransition {
  roles_text: string;
}

const DOCSTATUS_OPTIONS = ["0", "1", "2"] as const;
const STYLE_OPTIONS = ["neutral", "info", "success", "warning", "danger"] as const;

function toEditableState(state: WorkflowState): EditableState {
  return {
    ...state,
    edit_roles_text: (state.edit_roles ?? []).join(", "),
    edit_locked: state.edit_roles?.length === 0,
    read_only_text: (state.read_only ?? []).join(", "),
    sla_text: state.sla_hours?.toString() ?? "",
  };
}

function toEditableTransition(transition: WorkflowTransition): EditableTransition {
  return { ...transition, roles_text: transition.roles.join(", ") };
}

function splitRoles(text: string): string[] {
  return text
    .split(",")
    .map((item) => item.trim())
    .filter((item) => item !== "");
}

function toPayloadState(state: EditableState): WorkflowState {
  const payload: WorkflowState = {
    name: state.name,
    docstatus: state.docstatus,
    style: state.style ?? "neutral",
  };
  if (state.edit_locked) payload.edit_roles = [];
  else if (state.edit_roles_text.trim() !== "")
    payload.edit_roles = splitRoles(state.edit_roles_text);
  if (state.read_only_text.trim() !== "") payload.read_only = splitRoles(state.read_only_text);
  if (state.sla_text.trim() !== "") payload.sla_hours = Number(state.sla_text);
  return payload;
}

function toPayloadTransition(transition: EditableTransition): WorkflowTransition {
  const payload: WorkflowTransition = {
    name: transition.name,
    from: transition.from,
    to: transition.to,
    roles: splitRoles(transition.roles_text),
  };
  if (transition.condition != null && transition.condition.trim() !== "") {
    payload.condition = transition.condition.trim();
  }
  if (transition.require_comment === true) payload.require_comment = true;
  if (transition.on_success != null && transition.on_success.trim() !== "") {
    payload.on_success = transition.on_success.trim();
  }
  return payload;
}

/** Read-only state/transition diagram: states as boxes, transitions as labeled rows. */
function WorkflowDiagram({ workflow }: { workflow: WorkflowDefinition }): JSX.Element {
  const width = 640;
  const rowHeight = 44;
  const height = Math.max(workflow.states.length, 1) * rowHeight + 24;
  return (
    <svg
      role="img"
      aria-label={`Workflow diagram for ${workflow.workflow}`}
      viewBox={`0 0 ${width} ${height}`}
      className="w-full rounded-md border border-border bg-card"
    >
      {workflow.states.map((state, index) => {
        const y = 12 + index * rowHeight;
        const incoming = workflow.transitions.filter((item) => item.to === state.name);
        return (
          <g key={state.name}>
            <rect
              x={12}
              y={y}
              width={200}
              height={32}
              rx={6}
              className="fill-muted stroke-border"
            />
            <text x={24} y={y + 21} className="fill-foreground" fontSize={13}>
              {state.name}
              {state.docstatus !== 0 ? ` (${state.docstatus})` : ""}
            </text>
            {incoming.map((item, itemIndex) => (
              <text
                // eslint-disable-next-line react/no-array-index-key -- positional list without a stable id; items are never reordered
                key={`${item.from}-${item.name}-${itemIndex}`}
                x={228}
                y={y + 14 + itemIndex * 14}
                className="fill-muted-foreground"
                fontSize={11}
              >
                {item.from} → {item.name}
              </text>
            ))}
          </g>
        );
      })}
    </svg>
  );
}

export function WorkflowDesignerPage(): JSX.Element {
  const { t } = useI18n();
  // The load effect reads the current translator without re-running on a language switch.
  const tRef = useRef(t);
  useEffect(() => {
    tRef.current = t;
  }, [t]);
  const { entity } = useParams<{ entity: string }>();
  const navigate = useNavigate();
  const isTenantAdmin = useIsTenantAdmin();
  const [entityInput, setEntityInput] = useState(entity ?? "");
  const [response, setResponse] = useState<WorkflowResponse | null>(null);
  const [states, setStates] = useState<EditableState[]>([]);
  const [transitions, setTransitions] = useState<EditableTransition[]>([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [preview, setPreview] = useState<string | null>(null);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- pre-existing state sync from loaded data; deriving it during render changes when the draft resets
    setEntityInput(entity ?? "");
  }, [entity]);

  useEffect(() => {
    if (entity === undefined || entity === "") {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- pre-existing state sync from loaded data; deriving it during render changes when the draft resets
      setLoading(false);
      return;
    }
    let cancelled = false;
    setLoading(true);
    setError(null);
    setNotice(null);
    setPreview(null);
    getApi()
      .getWorkflow(entity)
      .then((data) => {
        if (cancelled) return;
        setResponse(data);
        const effective = data.workflow ?? data.base;
        setStates((effective?.states ?? []).map(toEditableState));
        setTransitions((effective?.transitions ?? []).map(toEditableTransition));
      })
      .catch((caught: unknown) => {
        if (!cancelled)
          setError(
            caught instanceof Error && caught.message !== ""
              ? caught.message
              : tRef.current("workflow.load_failed"),
          );
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [entity]);

  /** The module's steps that this workflow lacks. */
  const offered = (response?.base?.transitions ?? []).filter(
    (step) => !transitions.some((own) => own.from === step.from && own.name === step.name),
  );

  /** Take a module step over, with the states it connects. Saving stores it. */
  function takeOver(step: WorkflowTransition): void {
    const known = new Set(states.map((state) => state.name));
    const missing = (response?.base?.states ?? []).filter(
      (state) => (state.name === step.from || state.name === step.to) && !known.has(state.name),
    );
    setStates((prev) => [...prev, ...missing.map(toEditableState)]);
    setTransitions((prev) => [...prev, toEditableTransition(step)]);
  }

  const stateNames = useMemo(() => states.map((state) => state.name), [states]);

  if (!isTenantAdmin) {
    return (
      <div role="alert">
        <p>{t("workflow.needs_admin")}</p>
      </div>
    );
  }

  async function onSave(): Promise<void> {
    if (entity === undefined || entity === "") return;
    setSaving(true);
    setError(null);
    setNotice(null);
    try {
      const saved = await getApi().putWorkflow(entity, {
        states: states.map(toPayloadState),
        transitions: transitions.map(toPayloadTransition),
      });
      setResponse(saved);
      const effective = saved.workflow ?? saved.base;
      setStates((effective?.states ?? []).map(toEditableState));
      setTransitions((effective?.transitions ?? []).map(toEditableTransition));
      setNotice(t("workflow.saved"));
    } catch (caught) {
      setError(
        caught instanceof Error && caught.message !== ""
          ? caught.message
          : t("workflow.save_failed"),
      );
    } finally {
      setSaving(false);
    }
  }

  async function onPreview(): Promise<void> {
    if (entity === undefined || entity === "") return;
    setError(null);
    setPreview(null);
    try {
      const data = await getApi().previewCustomization(entity, {
        kind: "workflow",
        workflow: {
          workflow: response?.workflow?.workflow ?? "tenant workflow",
          states: states.map(toPayloadState),
          transitions: transitions.map(toPayloadTransition),
        },
      });
      setPreview(
        data.kind === "workflow" ? t("workflow.preview_ceiling") : t("workflow.preview_ok"),
      );
    } catch (caught) {
      setError(
        caught instanceof Error && caught.message !== ""
          ? caught.message
          : t("workflow.preview_failed"),
      );
    }
  }

  async function onReset(): Promise<void> {
    if (entity === undefined || entity === "") return;
    setSaving(true);
    setError(null);
    try {
      await getApi().deleteWorkflow(entity);
      const data = await getApi().getWorkflow(entity);
      setResponse(data);
      setStates((data.workflow?.states ?? data.base?.states ?? []).map(toEditableState));
      setTransitions(
        (data.workflow?.transitions ?? data.base?.transitions ?? []).map(toEditableTransition),
      );
      setNotice(t("workflow.reset_done"));
    } catch (caught) {
      setError(
        caught instanceof Error && caught.message !== ""
          ? caught.message
          : t("workflow.reset_failed"),
      );
    } finally {
      setSaving(false);
    }
  }

  return (
    <section aria-label={t("workflow.designer_label")} className="mx-auto w-full max-w-5xl">
      <div className="mb-1 flex flex-wrap items-center gap-2">
        <Link
          to="/app/admin/access"
          aria-label={t("workflow.back_label")}
          className="inline-flex min-h-[44px] min-w-[44px] items-center justify-center rounded-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          <ArrowLeft className="size-4" aria-hidden="true" />
        </Link>
        <h1 className="flex min-w-0 flex-1 items-center gap-2 break-words text-2xl font-semibold tracking-tight">
          <GitBranch className="size-5 shrink-0" aria-hidden="true" />
          {t("workflow.title")}
        </h1>
      </div>
      <form
        aria-label={t("workflow.entity_form_label")}
        className="mb-4 flex max-w-full flex-col gap-1.5 sm:max-w-md"
        onSubmit={(event) => {
          event.preventDefault();
          if (entityInput.trim() !== "")
            void navigate(`/app/admin/workflows/${entityInput.trim()}`);
        }}
      >
        <Label htmlFor="workflow-entity">{t("workflow.entity_label")}</Label>
        <div className="flex gap-2">
          <Input
            id="workflow-entity"
            value={entityInput}
            onChange={(event) => setEntityInput(event.target.value)}
            placeholder={t("workflow.entity_placeholder")}
          />
          <Button type="submit" variant="outline">
            Load
          </Button>
        </div>
      </form>
      {loading ? (
        <Card>
          <CardContent className="flex flex-col gap-2 p-4" role="status">
            <span className="sr-only">{t("workflow.loading")}</span>
            <Skeleton className="h-8 w-1/3" />
            <Skeleton className="h-[52px] w-full" />
          </CardContent>
        </Card>
      ) : entity === undefined || entity === "" ? (
        <p className="text-sm text-muted-foreground">{t("workflow.empty")}</p>
      ) : error === null || response !== null ? (
        <div className="flex flex-col gap-4">
          {error !== null && (
            <p role="alert" className="text-sm text-destructive">
              {error}
            </p>
          )}
          {notice !== null && (
            <p role="status" className="text-sm text-muted-foreground">
              {notice}
            </p>
          )}
          {preview !== null && (
            <p role="status" className="text-sm text-muted-foreground">
              {preview}
            </p>
          )}
          {response?.orphan_reason != null && (
            <div
              role="alert"
              className="rounded-md border border-destructive bg-card p-3 text-sm text-destructive"
            >
              <p className="font-medium">{t("workflow.invalid.title", { entity })}</p>
              <p>{t("workflow.invalid.fix", { problem: response.orphan_reason })}</p>
            </div>
          )}
          {offered.length > 0 && (
            <div role="note" className="rounded-md border border-border bg-card p-3 text-sm">
              <p>
                {t("workflow.offers.hint")}
                {response?.orphan_reason == null && <> {t("workflow.offers.optional")}</>}
              </p>
              <div className="mt-2 flex flex-wrap gap-2">
                {offered.map((step) => (
                  <Button
                    key={`${step.from}-${step.name}`}
                    type="button"
                    variant="outline"
                    size="sm"
                    onClick={() => takeOver(step)}
                  >
                    <Plus className="size-4" aria-hidden="true" />
                    {t("workflow.offers.add", { step: `${step.name}: ${step.from} → ${step.to}` })}
                  </Button>
                ))}
              </div>
            </div>
          )}
          {response !== null && response.workflow === null && response.base === null && (
            <p className="text-sm text-muted-foreground">{t("workflow.no_base", { entity })}</p>
          )}
          <Card>
            <CardHeader>
              <CardTitle className="text-[15px]">{t("workflow.states_title")}</CardTitle>
            </CardHeader>
            <CardContent className="flex flex-col gap-3">
              {states.map((state, index) => (
                <fieldset
                  // eslint-disable-next-line react/no-array-index-key -- positional list without a stable id; items are never reordered
                  key={`${state.name}-${index}`}
                  className="flex flex-col gap-2 rounded-md border border-border p-3"
                >
                  <legend className="px-1 text-sm font-medium">
                    {state.name === "" ? t("workflow.state_n", { n: index + 1 }) : state.name}
                  </legend>
                  <div className="grid gap-2 sm:grid-cols-2">
                    <div className="flex flex-col gap-1.5">
                      <Label htmlFor={`state-name-${index}`}>{t("workflow.state_name")}</Label>
                      <Input
                        id={`state-name-${index}`}
                        value={state.name}
                        onChange={(event) =>
                          setStates((prev) =>
                            prev.map((item, at) =>
                              at === index ? { ...item, name: event.target.value } : item,
                            ),
                          )
                        }
                      />
                    </div>
                    <div className="flex gap-2">
                      <div className="flex flex-1 flex-col gap-1.5">
                        <Label htmlFor={`state-docstatus-${index}`}>
                          {t("workflow.docstatus")}
                        </Label>
                        <Select
                          value={String(state.docstatus)}
                          onValueChange={(value) =>
                            setStates((prev) =>
                              prev.map((item, at) =>
                                at === index
                                  ? { ...item, docstatus: Number(value) as 0 | 1 | 2 }
                                  : item,
                              ),
                            )
                          }
                        >
                          <SelectTrigger id={`state-docstatus-${index}`}>
                            {String(state.docstatus)}
                          </SelectTrigger>
                          <SelectContent>
                            {DOCSTATUS_OPTIONS.map((option) => (
                              <SelectItem key={option} value={option}>
                                {option}
                              </SelectItem>
                            ))}
                          </SelectContent>
                        </Select>
                      </div>
                      <div className="flex flex-1 flex-col gap-1.5">
                        <Label htmlFor={`state-style-${index}`}>{t("workflow.style")}</Label>
                        <Select
                          value={state.style ?? "neutral"}
                          onValueChange={(value) =>
                            setStates((prev) =>
                              prev.map((item, at) =>
                                at === index
                                  ? {
                                      ...item,
                                      style: value as EditableState["style"],
                                    }
                                  : item,
                              ),
                            )
                          }
                        >
                          <SelectTrigger id={`state-style-${index}`}>
                            {state.style ?? "neutral"}
                          </SelectTrigger>
                          <SelectContent>
                            {STYLE_OPTIONS.map((option) => (
                              <SelectItem key={option} value={option}>
                                {option}
                              </SelectItem>
                            ))}
                          </SelectContent>
                        </Select>
                      </div>
                    </div>
                    <div className="flex flex-col gap-1.5">
                      <Label htmlFor={`state-edit-${index}`}>{t("workflow.edit_roles")}</Label>
                      <Input
                        id={`state-edit-${index}`}
                        value={state.edit_roles_text}
                        disabled={state.edit_locked}
                        placeholder={
                          state.edit_locked ? undefined : t("workflow.roles_placeholder")
                        }
                        onChange={(event) =>
                          setStates((prev) =>
                            prev.map((item, at) =>
                              at === index
                                ? { ...item, edit_roles_text: event.target.value }
                                : item,
                            ),
                          )
                        }
                      />
                    </div>
                    <div className="flex items-center gap-2">
                      <Checkbox
                        id={`state-edit-locked-${index}`}
                        checked={state.edit_locked}
                        onCheckedChange={(checked) =>
                          setStates((prev) =>
                            prev.map((item, at) =>
                              at === index ? { ...item, edit_locked: checked === true } : item,
                            ),
                          )
                        }
                      />
                      <Label htmlFor={`state-edit-locked-${index}`}>
                        {t("workflow.edit_locked")}
                      </Label>
                    </div>
                    <div className="flex flex-col gap-1.5">
                      <Label htmlFor={`state-readonly-${index}`}>
                        Read-only fields (comma-separated)
                      </Label>
                      <Input
                        id={`state-readonly-${index}`}
                        value={state.read_only_text}
                        onChange={(event) =>
                          setStates((prev) =>
                            prev.map((item, at) =>
                              at === index ? { ...item, read_only_text: event.target.value } : item,
                            ),
                          )
                        }
                      />
                    </div>
                    <div className="flex flex-col gap-1.5">
                      <Label htmlFor={`state-sla-${index}`}>{t("workflow.sla")}</Label>
                      <Input
                        id={`state-sla-${index}`}
                        value={state.sla_text}
                        inputMode="decimal"
                        onChange={(event) =>
                          setStates((prev) =>
                            prev.map((item, at) =>
                              at === index ? { ...item, sla_text: event.target.value } : item,
                            ),
                          )
                        }
                      />
                    </div>
                  </div>
                  <div>
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      onClick={() => setStates((prev) => prev.filter((_, at) => at !== index))}
                    >
                      <Trash2 className="size-4" aria-hidden="true" />
                      Remove state
                    </Button>
                  </div>
                </fieldset>
              ))}
              <div>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() =>
                    setStates((prev) => [
                      ...prev,
                      {
                        name: "",
                        docstatus: 0,
                        style: "neutral",
                        edit_roles_text: "",
                        edit_locked: false,
                        read_only_text: "",
                        sla_text: "",
                      },
                    ])
                  }
                >
                  <Plus className="size-4" aria-hidden="true" />
                  {t("workflow.add_state")}
                </Button>
              </div>
            </CardContent>
          </Card>
          <Card>
            <CardHeader>
              <CardTitle className="text-[15px]">{t("workflow.transitions_title")}</CardTitle>
            </CardHeader>
            <CardContent className="flex flex-col gap-3">
              {transitions.map((transition, index) => (
                <fieldset
                  // eslint-disable-next-line react/no-array-index-key -- positional list without a stable id; items are never reordered
                  key={`${transition.name}-${index}`}
                  className="flex flex-col gap-2 rounded-md border border-border p-3"
                >
                  <legend className="px-1 text-sm font-medium">
                    {transition.name === "" ? `Transition ${index + 1}` : transition.name}
                  </legend>
                  <div className="grid gap-2 sm:grid-cols-2">
                    <div className="flex flex-col gap-1.5">
                      <Label htmlFor={`transition-name-${index}`}>
                        {t("workflow.transition_name")}
                      </Label>
                      <Input
                        id={`transition-name-${index}`}
                        value={transition.name}
                        onChange={(event) =>
                          setTransitions((prev) =>
                            prev.map((item, at) =>
                              at === index ? { ...item, name: event.target.value } : item,
                            ),
                          )
                        }
                      />
                    </div>
                    <div className="flex flex-col gap-1.5">
                      <Label htmlFor={`transition-roles-${index}`}>
                        {t("workflow.transition_roles")}
                      </Label>
                      <Input
                        id={`transition-roles-${index}`}
                        value={transition.roles_text}
                        onChange={(event) =>
                          setTransitions((prev) =>
                            prev.map((item, at) =>
                              at === index ? { ...item, roles_text: event.target.value } : item,
                            ),
                          )
                        }
                      />
                    </div>
                    <div className="flex flex-col gap-1.5">
                      <Label htmlFor={`transition-from-${index}`}>{t("workflow.from")}</Label>
                      <Select
                        value={transition.from}
                        onValueChange={(value) =>
                          setTransitions((prev) =>
                            prev.map((item, at) =>
                              at === index ? { ...item, from: value } : item,
                            ),
                          )
                        }
                      >
                        <SelectTrigger id={`transition-from-${index}`}>
                          {transition.from === "" ? "Select state" : transition.from}
                        </SelectTrigger>
                        <SelectContent>
                          {stateNames.map((name) => (
                            <SelectItem key={name} value={name}>
                              {name === "" ? "(unnamed)" : name}
                            </SelectItem>
                          ))}
                        </SelectContent>
                      </Select>
                    </div>
                    <div className="flex flex-col gap-1.5">
                      <Label htmlFor={`transition-to-${index}`}>{t("workflow.to")}</Label>
                      <Select
                        value={transition.to}
                        onValueChange={(value) =>
                          setTransitions((prev) =>
                            prev.map((item, at) => (at === index ? { ...item, to: value } : item)),
                          )
                        }
                      >
                        <SelectTrigger id={`transition-to-${index}`}>
                          {transition.to === "" ? "Select state" : transition.to}
                        </SelectTrigger>
                        <SelectContent>
                          {stateNames.map((name) => (
                            <SelectItem key={name} value={name}>
                              {name === "" ? "(unnamed)" : name}
                            </SelectItem>
                          ))}
                        </SelectContent>
                      </Select>
                    </div>
                    <div className="flex flex-col gap-1.5 sm:col-span-2">
                      <Label htmlFor={`transition-condition-${index}`}>
                        Condition (optional, for example doc.total &gt; 100)
                      </Label>
                      <Input
                        id={`transition-condition-${index}`}
                        value={transition.condition ?? ""}
                        onChange={(event) =>
                          setTransitions((prev) =>
                            prev.map((item, at) =>
                              at === index ? { ...item, condition: event.target.value } : item,
                            ),
                          )
                        }
                      />
                    </div>
                    <label
                      htmlFor={`transition-comment-${index}`}
                      className="flex items-center gap-2 text-sm"
                    >
                      <Checkbox
                        id={`transition-comment-${index}`}
                        checked={transition.require_comment === true}
                        onCheckedChange={(checked) =>
                          setTransitions((prev) =>
                            prev.map((item, at) =>
                              at === index ? { ...item, require_comment: checked === true } : item,
                            ),
                          )
                        }
                      />
                      Require a comment
                    </label>
                  </div>
                  <div>
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      onClick={() => setTransitions((prev) => prev.filter((_, at) => at !== index))}
                    >
                      <Trash2 className="size-4" aria-hidden="true" />
                      Remove transition
                    </Button>
                  </div>
                </fieldset>
              ))}
              <div>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() =>
                    setTransitions((prev) => [
                      ...prev,
                      {
                        name: "",
                        from: stateNames[0] ?? "",
                        to: stateNames[0] ?? "",
                        roles: [],
                        roles_text: "",
                      },
                    ])
                  }
                >
                  <Plus className="size-4" aria-hidden="true" />
                  {t("workflow.add_transition")}
                </Button>
              </div>
            </CardContent>
          </Card>
          {(response?.workflow ?? response?.base) != null && (
            <Card>
              <CardHeader>
                <CardTitle className="text-[15px]">{t("workflow.diagram")}</CardTitle>
              </CardHeader>
              <CardContent>
                <WorkflowDiagram
                  workflow={(response?.workflow ?? response?.base) as WorkflowDefinition}
                />
              </CardContent>
            </Card>
          )}
          <div className="flex flex-wrap items-center gap-2">
            <Button type="button" disabled={saving} onClick={() => void onPreview()}>
              Preview
            </Button>
            <Button type="button" disabled={saving} onClick={() => void onSave()}>
              {saving ? t("access.common.saving") : t("workflow.save")}
            </Button>
            <Button
              type="button"
              variant="outline"
              disabled={saving || response?.customized !== true}
              onClick={() => void onReset()}
            >
              <RotateCcw className="size-4" aria-hidden="true" />
              {t("workflow.reset_btn")}
            </Button>
          </div>
          <div>
            <Label htmlFor="workflow-yaml-note">{t("workflow.validation")}</Label>
            <Textarea id="workflow-yaml-note" readOnly rows={3} value={t("workflow.yaml_hint")} />
          </div>
        </div>
      ) : (
        <p role="alert" className="text-sm text-destructive">
          {/* eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime */}
          {error ?? t("workflow.load_failed_generic")}
        </p>
      )}
    </section>
  );
}
