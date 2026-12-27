/** The settings of one element, for every label size or for one of them. */
import { useI18n, type FieldDef } from "@justerp/engine";
import {
  Button,
  CheckWidget,
  DataWidget,
  DecimalWidget,
  IntWidget,
  SelectWidget,
} from "@justerp/ui";
import type { JSX } from "react";
import {
  SYMBOLOGIES,
  clearOverrides,
  elementFor,
  isOverridden,
  localText,
  setProperty,
  withLocalText,
  type Definition,
} from "./definition.js";
import { FieldPicker } from "./FieldPicker.js";
import type { FieldOption } from "./labelsApi.js";

export interface ElementFormProps {
  definition: Definition;
  id: string;
  /** Change this size only (`"50x30"`); `null` for all sizes. */
  size: string | null;
  fields: FieldOption[];
  onChange: (definition: Definition) => void;
}

const ALIGNMENTS = ["left", "center", "right"] as const;

export function ElementForm({
  definition,
  id,
  size,
  fields,
  onChange,
}: ElementFormProps): JSX.Element | null {
  const { t, language } = useI18n();
  const element = elementFor(definition, id, size);
  if (element === null) return null;

  const set = (property: string, value: unknown): void =>
    onChange(setProperty(definition, id, size, property, value));

  const def = (name: string, type: string, label: string, choices?: string[]): FieldDef => ({
    name,
    type,
    label: t(`labels.element.${label}`),
    options: {
      ...(choices === undefined
        ? {}
        : {
            choices: choices.map((value) => ({
              value,
              label: t(`labels.element.${name}.${value}`),
            })),
          }),
      ...(size !== null && isOverridden(definition, id, size, name)
        ? { help: t("labels.editor.overridden") }
        : {}),
    },
  });

  const number = (name: string, label = name, optional = false): JSX.Element => (
    <DecimalWidget
      key={name}
      def={def(name, "decimal", label)}
      value={element[name]}
      locale={language}
      onChange={(value) => {
        // An emptied box stays empty while it is edited; the label keeps the
        // last number, which comes back when the box is left like that.
        if (value === null && !optional) return;
        const parsed = value === null ? null : Number(value);
        if (parsed === null || Number.isFinite(parsed)) set(name, parsed);
      }}
    />
  );
  const choice = (name: string, choices: readonly string[]): JSX.Element => (
    <SelectWidget
      key={name}
      // Every choice of an element has a value; there is nothing to empty.
      def={{ ...def(name, "select", name, [...choices]), required: true }}
      value={element[name]}
      onChange={(value) => {
        if (typeof value === "string") set(name, value);
      }}
    />
  );
  const check = (name: string): JSX.Element => (
    <CheckWidget
      key={name}
      def={def(name, "check", name)}
      value={element[name]}
      onChange={(value) => set(name, value === true)}
    />
  );
  const text = (name: string): JSX.Element => (
    <DataWidget
      key={name}
      def={def(name, "data", name)}
      value={localText(element[name], language)}
      onChange={(value) =>
        set(name, withLocalText(element[name], language, typeof value === "string" ? value : ""))
      }
    />
  );

  /** Distance from the anchor and extent along one axis. */
  const axis = (letter: "x" | "y", extent: "width" | "height"): JSX.Element[] => {
    const anchor = String(element[`anchor_${letter}`]);
    return [
      choice(
        `anchor_${letter}`,
        letter === "x"
          ? ["left", "center", "right", "stretch"]
          : ["top", "middle", "bottom", "stretch"],
      ),
      number(letter, `${letter}.${anchor}`),
      anchor === "stretch"
        ? number(`margin_end_${letter}`)
        : number(extent, element.type === "line" ? `line_${extent}` : extent),
    ];
  };

  const styled = element.type === "text" || element.type === "field";
  const overridden = size !== null && definition.sizes[size]?.[id] !== undefined;
  return (
    <div className="flex flex-col gap-5">
      {overridden ? (
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="self-start"
          onClick={() => onChange(clearOverrides(definition, id, size))}
        >
          {t("labels.editor.clear_overrides", { size })}
        </Button>
      ) : null}
      {element.type === "text" ? text("text") : null}
      {element.type === "field" || element.type === "barcode" ? (
        <FieldPicker
          label={t("labels.element.value")}
          required
          value={typeof element.value === "string" ? element.value : ""}
          fields={fields}
          onChange={(value) => set("value", value)}
        />
      ) : null}
      {element.type === "field" ? (
        <div className="grid gap-4 sm:grid-cols-2">
          {text("prefix")}
          {text("suffix")}
        </div>
      ) : null}
      {element.type === "barcode" ? (
        <div className="grid gap-4 sm:grid-cols-3">
          {choice("symbology", SYMBOLOGIES)}
          {choice("align", ALIGNMENTS)}
          {element.symbology === "code128" || element.symbology === "ean13"
            ? check("show_text")
            : null}
        </div>
      ) : null}
      <div className="grid items-start gap-4 sm:grid-cols-3">
        {axis("x", "width")}
        {axis("y", "height")}
        {element.type === "line" || element.type === "box" ? number("thickness") : null}
      </div>
      {styled ? (
        <div className="grid items-start gap-4 sm:grid-cols-3">
          {number("font_size")}
          {number("min_font_size", "min_font_size", true)}
          {check("bold")}
          {choice("align", ALIGNMENTS)}
          {choice("valign", ["top", "middle", "bottom"])}
          {check("wrap")}
          {element.wrap === true ? (
            <IntWidget
              def={def("max_lines", "int", "max_lines")}
              value={element.max_lines}
              locale={language}
              onChange={(value) => set("max_lines", typeof value === "number" ? value : null)}
            />
          ) : null}
        </div>
      ) : null}
      {check("hidden")}
    </div>
  );
}
