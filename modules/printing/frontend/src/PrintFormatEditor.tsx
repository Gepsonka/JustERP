import { formatTime, useI18n } from "@justerp/engine";
import {
  Badge,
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
  SelectValue,
  Separator,
  Textarea,
} from "@justerp/ui";
import { Printer } from "lucide-react";
import { type JSX, useCallback, useEffect, useRef, useState } from "react";
import { useParams } from "react-router-dom";
import {
  createPrintingClient,
  type FormatField,
  type FormatVersion,
  type PrintFormat,
} from "./printingApi.js";

const PAPER_SIZES = ["A3", "A4", "A5", "Letter", "Legal", "Custom"] as const;
const ORIENTATIONS = ["portrait", "landscape"] as const;

function errorMessage(caught: unknown): string {
  return caught instanceof Error ? caught.message : "Something went wrong";
}

/**
 * Print format editor page (`/printing/formats/:formatId`, issue #51).
 *
 * Left: template source (plain textarea — no heavy editor dependency),
 * paper geometry, and flags. Right: a live preview rendered by the
 * server into a sandboxed `<iframe sandbox="">`, so even a hostile
 * pasted template cannot run scripts in the editor. The variable picker
 * lists the entity's `{{ doc.* }}` fields with one-click insert.
 */
export function PrintFormatEditor(): JSX.Element {
  const { language } = useI18n();
  const { formatId } = useParams();
  const clientRef = useRef(createPrintingClient());
  const templateRef = useRef<HTMLTextAreaElement | null>(null);
  const previewRef = useRef<AbortController | null>(null);
  const [format, setFormat] = useState<PrintFormat | null>(null);
  const [fields, setFields] = useState<FormatField[]>([]);
  const [versions, setVersions] = useState<FormatVersion[]>([]);
  const [previewHtml, setPreviewHtml] = useState<string>("");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [storedDefault, setStoredDefault] = useState(false);
  const [savedAt, setSavedAt] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    async function load(): Promise<void> {
      if (!formatId) {
        setLoadError("No print format selected.");
        setLoading(false);
        return;
      }
      try {
        const client = clientRef.current;
        const row = await client.getFormat(formatId);
        if (cancelled) return;
        setFormat(row);
        setStoredDefault(row.is_default);
        setPreviewHtml("");
        try {
          const history = await client.listVersions(row.id);
          // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- `cancelled` is flipped by the effect cleanup; TypeScript narrows it to its initial value
          if (!cancelled) setVersions(history);
        } catch {
          // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- `cancelled` is flipped by the effect cleanup; TypeScript narrows it to its initial value
          if (!cancelled) setVersions([]);
        }
        try {
          const vars = await client.formatFields(row.entity);
          // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- `cancelled` is flipped by the effect cleanup; TypeScript narrows it to its initial value
          if (!cancelled) setFields(vars);
        } catch {
          // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- `cancelled` is flipped by the effect cleanup; TypeScript narrows it to its initial value
          if (!cancelled) setFields([]);
        }
      } catch (caught) {
        if (!cancelled) setLoadError(errorMessage(caught));
      } finally {
        if (!cancelled) setLoading(false);
      }
    }
    void load();
    return () => {
      cancelled = true;
    };
  }, [formatId]);

  const refreshPreview = useCallback(async () => {
    if (!format) return;
    // The server stops a preview nobody waits for; a tenant has one place for them.
    previewRef.current?.abort();
    const asked = new AbortController();
    previewRef.current = asked;
    setPreviewError(null);
    try {
      const result = await clientRef.current.previewFormat(
        format.id,
        { entity: format.entity, sample: true },
        asked.signal,
      );
      if (!asked.signal.aborted) setPreviewHtml(result.html);
    } catch (caught) {
      if (asked.signal.aborted) return;
      setPreviewError(`Preview failed: ${errorMessage(caught)}`);
    }
  }, [format]);

  useEffect(() => {
    if (!format) return;
    const timer = window.setTimeout(() => void refreshPreview(), 600);
    return () => window.clearTimeout(timer);
  }, [format, refreshPreview]);

  useEffect(() => () => previewRef.current?.abort(), []);

  function patch(patch: Partial<PrintFormat>): void {
    setFormat((current) => (current === null ? current : { ...current, ...patch }));
    setSavedAt(null);
  }

  function insertVariable(name: string): void {
    const snippet = `{{ doc.${name} }}`;
    const area = templateRef.current;
    if (!format || !area) {
      patch({ template: `${format?.template ?? ""}${snippet}` });
      return;
    }
    // A pristine field reports 0/0: append instead of prepending.
    // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- jsdom and older browsers can lack this API although lib.dom types it as always present
    const touched = (area.selectionStart ?? 0) > 0 || (area.selectionEnd ?? 0) > 0;
    const start = touched
      ? // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- jsdom and older browsers can lack this API although lib.dom types it as always present
        (area.selectionStart ?? format.template.length)
      : format.template.length;
    // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- jsdom and older browsers can lack this API although lib.dom types it as always present
    const end = touched ? (area.selectionEnd ?? format.template.length) : format.template.length;
    const next = `${format.template.slice(0, start)}${snippet}${format.template.slice(end)}`;
    patch({ template: next });
    requestAnimationFrame(() => {
      area.focus();
      const caret = start + snippet.length;
      area.setSelectionRange(caret, caret);
    });
  }

  async function onSave(): Promise<void> {
    if (!format) return;
    setSaving(true);
    setSaveError(null);
    try {
      const saved = await clientRef.current.updateFormat(format.id, {
        title: format.title,
        template: format.template,
        header_html: format.header_html,
        footer_html: format.footer_html,
        header_first_page_html: format.header_first_page_html,
        footer_first_page_html: format.footer_first_page_html,
        paper_size: format.paper_size,
        orientation: format.orientation,
        margin_top_mm: format.margin_top_mm,
        margin_bottom_mm: format.margin_bottom_mm,
        margin_left_mm: format.margin_left_mm,
        margin_right_mm: format.margin_right_mm,
        custom_width_mm: format.custom_width_mm,
        custom_height_mm: format.custom_height_mm,
        show_page_numbers: format.show_page_numbers,
        show_watermark: format.show_watermark,
        // Only a change made here: another format may be the default by now.
        ...(format.is_default === storedDefault ? {} : { is_default: format.is_default }),
        disabled: format.disabled,
      });
      setFormat(saved);
      setStoredDefault(saved.is_default);
      setSavedAt(formatTime(new Date(), language));
      try {
        setVersions(await clientRef.current.listVersions(saved.id));
      } catch {
        /* versions stay as they were on failure */
      }
      await refreshPreview();
    } catch (caught) {
      setSaveError(errorMessage(caught));
    } finally {
      setSaving(false);
    }
  }

  async function onRestore(version: number): Promise<void> {
    if (!format) return;
    setSaving(true);
    setSaveError(null);
    try {
      const restored = await clientRef.current.restoreVersion(format.id, version);
      setFormat(restored);
      setStoredDefault(restored.is_default);
      setVersions(await clientRef.current.listVersions(restored.id));
      setSavedAt(formatTime(new Date(), language));
      await refreshPreview();
    } catch (caught) {
      setSaveError(errorMessage(caught));
    } finally {
      setSaving(false);
    }
  }

  if (loading) return <p role="status">Loading print format…</p>;
  if (loadError !== null || format === null) {
    return (
      <p role="alert">
        {loadError ?? "Print format not found."}{" "}
        <a href="/printing/formats">Back to print formats</a>
      </p>
    );
  }

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-2">
        <Printer size={20} aria-hidden />
        <h1 className="text-xl font-semibold">
          {format.title} <span className="text-muted-foreground text-sm">({format.entity})</span>
        </h1>
        {format.is_system ? <Badge variant="secondary">Module format</Badge> : null}
        {format.disabled ? <Badge variant="destructive">Disabled</Badge> : null}
        <span className="ms-auto flex items-center gap-2">
          {savedAt !== null ? (
            <span role="status" className="text-muted-foreground text-sm">
              Saved at {savedAt}
            </span>
          ) : null}
          <Button type="button" onClick={() => void onSave()} disabled={saving}>
            {saving ? "Saving…" : "Save"}
          </Button>
        </span>
      </div>
      {saveError !== null ? <p role="alert">{saveError}</p> : null}
      {previewError !== null ? <p role="alert">{previewError}</p> : null}

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>Template</CardTitle>
          </CardHeader>
          <CardContent className="flex flex-col gap-3">
            <div className="flex flex-col gap-1">
              <Label htmlFor="pf-title">Title</Label>
              <Input
                id="pf-title"
                value={format.title}
                onChange={(event) => patch({ title: event.target.value })}
              />
            </div>
            <div className="flex flex-col gap-1">
              <Label htmlFor="pf-template">Jinja HTML template</Label>
              <Textarea
                id="pf-template"
                ref={templateRef}
                value={format.template}
                rows={16}
                className="font-mono text-xs"
                onChange={(event) => patch({ template: event.target.value })}
              />
              <p className="text-muted-foreground text-xs">
                Variables render HTML-escaped. Misspelled names fail loudly. See the variable picker
                for available fields.
              </p>
            </div>
            <div className="flex flex-col gap-1">
              <Label htmlFor="pf-header">Header HTML</Label>
              <Textarea
                id="pf-header"
                value={format.header_html}
                rows={3}
                className="font-mono text-xs"
                onChange={(event) => patch({ header_html: event.target.value })}
              />
            </div>
            <div className="flex flex-col gap-1">
              <Label htmlFor="pf-footer">Footer HTML</Label>
              <Textarea
                id="pf-footer"
                value={format.footer_html}
                rows={3}
                className="font-mono text-xs"
                onChange={(event) => patch({ footer_html: event.target.value })}
              />
            </div>
            <div className="flex flex-col gap-1">
              <Label htmlFor="pf-header-first">First-page header HTML (letterhead variant)</Label>
              <Textarea
                id="pf-header-first"
                value={format.header_first_page_html}
                rows={2}
                className="font-mono text-xs"
                onChange={(event) => patch({ header_first_page_html: event.target.value })}
              />
            </div>
            <div className="flex flex-col gap-1">
              <Label htmlFor="pf-footer-first">First-page footer HTML (letterhead variant)</Label>
              <Textarea
                id="pf-footer-first"
                value={format.footer_first_page_html}
                rows={2}
                className="font-mono text-xs"
                onChange={(event) => patch({ footer_first_page_html: event.target.value })}
              />
            </div>
          </CardContent>
        </Card>

        <div className="flex flex-col gap-4">
          <Card>
            <CardHeader>
              <CardTitle>Paper</CardTitle>
            </CardHeader>
            <CardContent className="flex flex-col gap-3">
              <div className="grid grid-cols-2 gap-3">
                <div className="flex flex-col gap-1">
                  <Label htmlFor="pf-paper">Paper size</Label>
                  <Select
                    value={format.paper_size}
                    onValueChange={(value) => patch({ paper_size: value })}
                  >
                    <SelectTrigger id="pf-paper">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {PAPER_SIZES.map((size) => (
                        <SelectItem key={size} value={size}>
                          {size}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
                <div className="flex flex-col gap-1">
                  <Label htmlFor="pf-orientation">Orientation</Label>
                  <Select
                    value={format.orientation}
                    onValueChange={(value) => patch({ orientation: value })}
                  >
                    <SelectTrigger id="pf-orientation">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {ORIENTATIONS.map((orientation) => (
                        <SelectItem key={orientation} value={orientation}>
                          {orientation}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
              </div>
              {format.paper_size === "Custom" ? (
                <div className="grid grid-cols-2 gap-3">
                  <div className="flex flex-col gap-1">
                    <Label htmlFor="pf-custom-width">Custom width (mm)</Label>
                    <Input
                      id="pf-custom-width"
                      type="number"
                      min={50}
                      max={2000}
                      value={format.custom_width_mm ?? ""}
                      onChange={(event) =>
                        patch({
                          custom_width_mm:
                            event.target.value === "" ? null : Number(event.target.value),
                        })
                      }
                    />
                  </div>
                  <div className="flex flex-col gap-1">
                    <Label htmlFor="pf-custom-height">Custom height (mm)</Label>
                    <Input
                      id="pf-custom-height"
                      type="number"
                      min={50}
                      max={2000}
                      value={format.custom_height_mm ?? ""}
                      onChange={(event) =>
                        patch({
                          custom_height_mm:
                            event.target.value === "" ? null : Number(event.target.value),
                        })
                      }
                    />
                  </div>
                </div>
              ) : null}
              <div className="grid grid-cols-4 gap-3">
                {(
                  [
                    ["margin_top_mm", "Top"],
                    ["margin_bottom_mm", "Bottom"],
                    ["margin_left_mm", "Left"],
                    ["margin_right_mm", "Right"],
                  ] as const
                ).map(([key, label]) => (
                  <div key={key} className="flex flex-col gap-1">
                    <Label htmlFor={`pf-${key}`}>{label} (mm)</Label>
                    <Input
                      id={`pf-${key}`}
                      type="number"
                      min={0}
                      max={100}
                      value={format[key]}
                      onChange={(event) => patch({ [key]: Number(event.target.value) })}
                    />
                  </div>
                ))}
              </div>
              <div className="flex flex-wrap items-center gap-4">
                <label className="flex items-center gap-2 text-sm">
                  <Checkbox
                    checked={format.show_page_numbers}
                    onCheckedChange={(checked) => patch({ show_page_numbers: checked === true })}
                    aria-label="Show page numbers"
                  />
                  Page numbers (Page X of Y)
                </label>
                <label className="flex items-center gap-2 text-sm">
                  <Checkbox
                    checked={format.show_watermark}
                    onCheckedChange={(checked) => patch({ show_watermark: checked === true })}
                    aria-label="Show watermark"
                  />
                  Draft/cancelled watermark
                </label>
              </div>
              <div className="flex flex-wrap items-center gap-4">
                <label className="flex items-center gap-2 text-sm">
                  <Checkbox
                    checked={format.is_default}
                    onCheckedChange={(checked) => patch({ is_default: checked === true })}
                    aria-label="Default for entity"
                  />
                  Default for entity
                </label>
                <label className="flex items-center gap-2 text-sm">
                  <Checkbox
                    checked={format.disabled}
                    onCheckedChange={(checked) => patch({ disabled: checked === true })}
                    aria-label="Disabled"
                  />
                  Disabled
                </label>
              </div>
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Variables</CardTitle>
            </CardHeader>
            <CardContent>
              {fields.length === 0 ? (
                <p className="text-muted-foreground text-sm">
                  No fields found for {format.entity}.
                </p>
              ) : (
                <ul className="flex flex-wrap gap-2">
                  {fields.map((field) => (
                    <li key={field.name}>
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        title={`${field.label} (${field.type})`}
                        onClick={() => insertVariable(field.name)}
                      >
                        {field.name}
                      </Button>
                    </li>
                  ))}
                </ul>
              )}
            </CardContent>
          </Card>
        </div>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Versions</CardTitle>
        </CardHeader>
        <CardContent>
          {versions.length === 0 ? (
            <p className="text-muted-foreground text-sm">No versions yet — save to pin one.</p>
          ) : (
            <ul className="flex flex-col gap-2">
              {versions.map((row) => (
                <li key={row.version} className="flex flex-wrap items-center gap-2 text-sm">
                  <span>
                    v{row.version} — {row.title}
                  </span>
                  <span className="text-muted-foreground">
                    {row.paper_size} {row.orientation}
                  </span>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    disabled={saving || row.version === format.template_version}
                    onClick={() => void onRestore(row.version)}
                  >
                    {row.version === format.template_version ? "Current" : "Restore as new"}
                  </Button>
                </li>
              ))}
            </ul>
          )}
        </CardContent>
      </Card>

      <Separator />
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            Live preview
            <Button type="button" variant="outline" size="sm" onClick={() => void refreshPreview()}>
              Refresh
            </Button>
          </CardTitle>
        </CardHeader>
        <CardContent>
          {previewHtml.length === 0 ? (
            <p role="status" className="text-muted-foreground text-sm">
              Rendering preview…
            </p>
          ) : (
            <iframe
              title="Print preview"
              sandbox=""
              srcDoc={previewHtml}
              className="h-[480px] w-full rounded border"
            />
          )}
        </CardContent>
      </Card>
    </div>
  );
}
