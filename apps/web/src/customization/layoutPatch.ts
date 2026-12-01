import type { LayoutNode, ViewOperation } from "@justerp/engine";

/** One field element the layout editor manages (always inside a section). */
export interface DraftField {
  /** Stable element id (the `ref` view ops target). */
  elementId: string;
  /** Module or custom field name. */
  field: string;
  /** Label the form shows before any rename (element label, else field label). */
  baseLabel: string;
  /** Effective hidden flag (starts at the compiled value). */
  hidden: boolean;
  /** Rename waiting to save (`null` means the base label). */
  label: string | null;
  /** Whether the compiled layout already hides this field. */
  initiallyHidden: boolean;
}

/** Section order plus each section's field-element order. */
export interface DraftSnapshot {
  sectionOrder: string[];
  sections: Record<string, string[]>;
}

/** The editor diffs `current` against `initial` to build the view patch. */
export interface LayoutDraft {
  initial: DraftSnapshot;
  current: DraftSnapshot;
  fields: Record<string, DraftField>;
  sectionLabels: Record<string, string | undefined>;
  /** Field elements outside any section: shown read-only, never patched. */
  readonlyFieldIds: string[];
}

function emptySnapshot(): DraftSnapshot {
  return { sectionOrder: [], sections: {} };
}

function cloneSnapshot(snapshot: DraftSnapshot): DraftSnapshot {
  return {
    sectionOrder: [...snapshot.sectionOrder],
    sections: Object.fromEntries(
      Object.entries(snapshot.sections).map(([section, ids]) => [section, [...ids]]),
    ),
  };
}

function sectionNodeLabel(node: LayoutNode): string | undefined {
  if ("section" in node) return node.section.label;
  return undefined;
}

function visitSections(nodes: LayoutNode[], visit: (node: LayoutNode) => void): void {
  for (const node of nodes) {
    if ("section" in node) visit(node);
    if ("tab" in node || "section" in node) visitSections(node.children ?? [], visit);
  }
}

/**
 * Build the editor draft from a compiled form layout. Sections keep their
 * tree identity (moves become `move` ops against section ids); field
 * elements outside any section are listed read-only.
 */
export function createDraft(
  layout: LayoutNode[],
  resolveLabel: (fieldName: string) => string,
): LayoutDraft {
  const snapshot = emptySnapshot();
  const fields: Record<string, DraftField> = {};
  const sectionLabels: Record<string, string | undefined> = {};
  visitSections(layout, (node) => {
    if (!("section" in node)) return;
    const sectionId = node.section.id;
    snapshot.sectionOrder.push(sectionId);
    snapshot.sections[sectionId] = [];
    sectionLabels[sectionId] = sectionNodeLabel(node);
    for (const child of node.children ?? []) {
      if (!("field" in child)) continue;
      const elementId = child.field.id;
      snapshot.sections[sectionId].push(elementId);
      const baseLabel = child.field.label ?? resolveLabel(child.field.field);
      fields[elementId] = {
        elementId,
        field: child.field.field,
        baseLabel,
        hidden: child.field.hidden === true,
        label: null,
        initiallyHidden: child.field.hidden === true,
      };
    }
  });

  const managed = new Set(Object.keys(fields));
  const readonlyFieldIds: string[] = [];
  const walk = (nodes: LayoutNode[]): void => {
    for (const node of nodes) {
      if ("field" in node && !managed.has(node.field.id)) readonlyFieldIds.push(node.field.id);
      if ("tab" in node || "section" in node || "table" in node) walk(node.children ?? []);
    }
  };
  walk(layout);
  return {
    initial: snapshot,
    current: cloneSnapshot(snapshot),
    fields: Object.fromEntries(Object.entries(fields).map(([id, field]) => [id, { ...field }])),
    sectionLabels,
    readonlyFieldIds,
  };
}

/** The effective label the preview shows for one field. */
export function effectiveLabel(field: DraftField): string {
  return field.label ?? field.baseLabel;
}

function cloneDraft(draft: LayoutDraft): LayoutDraft {
  return {
    initial: draft.initial,
    current: cloneSnapshot(draft.current),
    fields: Object.fromEntries(
      Object.entries(draft.fields).map(([id, field]) => [id, { ...field }]),
    ),
    sectionLabels: { ...draft.sectionLabels },
    readonlyFieldIds: [...draft.readonlyFieldIds],
  };
}

/** Move a field to another position (same or another section). */
export function moveField(
  draft: LayoutDraft,
  elementId: string,
  toSection: string,
  toIndex: number,
): LayoutDraft {
  if (draft.fields[elementId] === undefined) return draft;
  if (draft.current.sections[toSection] === undefined) return draft;
  const next = cloneDraft(draft);
  for (const ids of Object.values(next.current.sections)) {
    const at = ids.indexOf(elementId);
    if (at !== -1) ids.splice(at, 1);
  }
  const target = next.current.sections[toSection];
  if (target === undefined) return draft;
  target.splice(Math.max(0, Math.min(toIndex, target.length)), 0, elementId);
  return next;
}

/** Move a field one step up or down inside its section. */
export function moveFieldVertical(
  draft: LayoutDraft,
  elementId: string,
  direction: -1 | 1,
): LayoutDraft {
  const entry = Object.entries(draft.current.sections).find(([, ids]) => ids.includes(elementId));
  if (entry === undefined) return draft;
  const [sectionId, ids] = entry;
  return moveField(draft, elementId, sectionId, ids.indexOf(elementId) + direction);
}

/** Move a section one step earlier or later in the layout. */
export function moveSection(draft: LayoutDraft, sectionId: string, direction: -1 | 1): LayoutDraft {
  const order = draft.current.sectionOrder;
  const from = order.indexOf(sectionId);
  if (from === -1) return draft;
  const to = Math.max(0, Math.min(order.length - 1, from + direction));
  if (to === from) return draft;
  const next = cloneDraft(draft);
  const [moved] = next.current.sectionOrder.splice(from, 1);
  if (moved === undefined) return draft;
  next.current.sectionOrder.splice(to, 0, moved);
  return next;
}

/** Hide or unhide a field (unhiding a compiled-hidden field writes it back). */
export function setFieldHidden(
  draft: LayoutDraft,
  elementId: string,
  hidden: boolean,
): LayoutDraft {
  if (draft.fields[elementId] === undefined) return draft;
  const next = cloneDraft(draft);
  const field = next.fields[elementId];
  if (field === undefined) return draft;
  field.hidden = hidden;
  return next;
}

/** Rename a field (`null`/blank restores the base label, dropping the op). */
export function setFieldLabel(
  draft: LayoutDraft,
  elementId: string,
  label: string | null,
): LayoutDraft {
  const current = draft.fields[elementId];
  if (current === undefined) return draft;
  const trimmed = label?.trim() ?? "";
  const next = cloneDraft(draft);
  const field = next.fields[elementId];
  if (field === undefined) return draft;
  field.label = trimmed === "" || trimmed === current.baseLabel ? null : trimmed;
  return next;
}

/** Drop every unsaved change (the compiled default shows again). */
export function resetDraft(draft: LayoutDraft): LayoutDraft {
  const next = cloneDraft(draft);
  next.current = cloneSnapshot(draft.initial);
  for (const field of Object.values(next.fields)) {
    field.hidden = field.initiallyHidden;
    field.label = null;
  }
  return next;
}

/** True when the draft differs from the compiled layout (Save enabled). */
export function isDirty(draft: LayoutDraft): boolean {
  return buildOperations(draft).length > 0;
}

function fieldMoveOperations(draft: LayoutDraft): ViewOperation[] {
  const operations: ViewOperation[] = [];
  const simulated: Record<string, string[]> = Object.fromEntries(
    Object.entries(draft.initial.sections).map(([section, ids]) => [section, [...ids]]),
  );
  const initialSectionOf = new Map<string, string>();
  for (const [sectionId, ids] of Object.entries(draft.initial.sections)) {
    for (const elementId of ids) initialSectionOf.set(elementId, sectionId);
  }
  const place = (sectionId: string, index: number, elementId: string): void => {
    operations.push({ op: "move", ref: elementId, target: sectionId, position: index });
    for (const ids of Object.values(simulated)) {
      const at = ids.indexOf(elementId);
      if (at !== -1) ids.splice(at, 1);
    }
    simulated[sectionId]?.splice(index, 0, elementId);
  };
  // First move the fields that changed section: their departure already
  // fixes the siblings they left behind, so this pass keeps patches minimal.
  for (const sectionId of draft.current.sectionOrder) {
    const wanted = draft.current.sections[sectionId] ?? [];
    simulated[sectionId] ??= [];
    for (let index = 0; index < wanted.length; index += 1) {
      const elementId = wanted[index];
      if (elementId === undefined) continue;
      if (initialSectionOf.get(elementId) === sectionId) continue;
      // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
      if (simulated[sectionId]?.[index] === elementId) continue;
      place(sectionId, index, elementId);
    }
  }
  // Then fix the order inside each section.
  for (const sectionId of draft.current.sectionOrder) {
    const wanted = draft.current.sections[sectionId] ?? [];
    simulated[sectionId] ??= [];
    for (let index = 0; index < wanted.length; index += 1) {
      const elementId = wanted[index];
      if (elementId === undefined) continue;
      const simulatedIds = simulated[sectionId];
      // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
      if (simulatedIds === undefined) continue;
      if (simulatedIds[index] === elementId) continue;
      place(sectionId, index, elementId);
    }
  }
  return operations;
}

function sectionMoveOperations(draft: LayoutDraft): ViewOperation[] {
  const operations: ViewOperation[] = [];
  const simulated = [...draft.initial.sectionOrder];
  const wanted = draft.current.sectionOrder;
  for (let guard = 0; guard < wanted.length * 2 + 1; guard += 1) {
    const mismatch = wanted.findIndex((sectionId, index) => simulated[index] !== sectionId);
    if (mismatch === -1) break;
    const ref = wanted[mismatch];
    const anchor = simulated[mismatch];
    if (ref === undefined || anchor === undefined) break;
    operations.push({ op: "move", ref, target: anchor, position: "before" });
    simulated.splice(simulated.indexOf(ref), 1);
    simulated.splice(simulated.indexOf(anchor), 0, ref);
  }
  return operations;
}

/**
 * Derive the minimal `view_patch` operations from the draft: field moves
 * (container + index, applied in order), section moves (sibling-relative),
 * then hide/unhide and renames. Applying them to the initial layout with
 * the patch engine reproduces the preview.
 */
export function buildOperations(draft: LayoutDraft): ViewOperation[] {
  const operations: ViewOperation[] = [
    ...fieldMoveOperations(draft),
    ...sectionMoveOperations(draft),
  ];
  for (const field of Object.values(draft.fields)) {
    if (field.hidden !== field.initiallyHidden) {
      operations.push(
        field.hidden
          ? { op: "hide", ref: field.elementId }
          : { op: "set_props", ref: field.elementId, props: { hidden: false } },
      );
    }
    if (field.label !== null) {
      operations.push({
        op: "set_props",
        ref: field.elementId,
        props: { label: field.label },
      });
    }
  }
  return operations;
}

/**
 * Apply the draft to a layout tree for the live preview (pure: the input
 * tree is never mutated). Hidden fields stay in the tree with their flag
 * so the preview can badge them.
 */
export function applyDraftToLayout(layout: LayoutNode[], draft: LayoutDraft): LayoutNode[] {
  const orderOf = (sectionId: string): string[] => draft.current.sections[sectionId] ?? [];
  const byElementId = new Map<string, LayoutNode>();
  const collect = (nodes: LayoutNode[]): void => {
    for (const node of nodes) {
      if ("field" in node) byElementId.set(node.field.id, node);
      if ("tab" in node || "section" in node || "table" in node) collect(node.children ?? []);
    }
  };
  collect(layout);
  const placed = new Set<string>();
  const transform = (nodes: LayoutNode[]): LayoutNode[] =>
    nodes.flatMap((node) => {
      if ("section" in node) {
        const wanted = orderOf(node.section.id);
        const ordered = wanted.flatMap((id) => {
          const child = byElementId.get(id);
          if (child === undefined) return [];
          placed.add(id);
          return [applyField(child)];
        });
        const rest = (node.children ?? []).filter((child) => !("field" in child));
        return [{ section: node.section, children: [...ordered, ...rest] }];
      }
      if ("tab" in node || "table" in node) {
        const kind = "tab" in node ? { tab: node.tab } : { table: node.table };
        return [{ ...kind, children: transform(node.children ?? []) }];
      }
      // A managed field only renders inside its draft section; anywhere
      // else (including its old section) it would duplicate the preview.
      if ("field" in node && draft.fields[node.field.id] !== undefined) {
        return placed.has(node.field.id) ? [] : [applyField(node)];
      }
      return [applyField(node)];
    });
  const applyField = (node: LayoutNode): LayoutNode => {
    if (!("field" in node)) return node;
    const field = draft.fields[node.field.id];
    if (field === undefined) return node;
    return {
      field: {
        ...node.field,
        ...(field.hidden ? { hidden: true as const } : {}),
        ...(field.label !== null ? { label: field.label } : {}),
      },
    };
  };
  return transform(structuredClone(layout));
}
