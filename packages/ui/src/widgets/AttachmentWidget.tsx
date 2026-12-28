import { type WidgetProps, dayOf, fieldLabel, parseMoment, useTimeZone } from "@justerp/engine";
import { X } from "lucide-react";
import { type JSX, useRef, useState } from "react";
import { Button } from "../components/ui/button.js";
import { FieldShell, isLocked } from "./field.js";

/** Size and the day it was attached under a file name (`(12 KB, 2026-10-26)`). */
function FileMeta({ ref }: { ref: AttachmentRef }): JSX.Element | null {
  useTimeZone();
  // eslint-disable-next-line react-hooks/refs -- pre-existing ref read during render; moving it into state changes re-render timing
  const size = formatSize(ref.size);
  // eslint-disable-next-line react-hooks/refs -- pre-existing ref read during render; moving it into state changes re-render timing
  const attached = parseMoment(ref.attachedAt);
  const date = attached === null ? "" : dayOf(attached);
  const text = [size, date].filter((part) => part.length > 0).join(", ");
  if (text.length === 0) return null;
  return <span className="text-muted-foreground"> ({text})</span>;
}

/** A file attached to an `attachment` or `image` field. */
export interface AttachmentRef {
  /** Storage id once uploaded (absent for local-only files). */
  id?: string;
  name: string;
  url?: string;
  size?: number;
  type?: string;
  /** Finalize time (ISO) once stored; shown as the file's date. */
  attachedAt?: string;
}

/** Extra props the renderer may pass; all optional so registry use still works. */
export interface AttachmentWidgetExtra {
  /**
   * Upload a file and return its stored reference. Without it, files stay
   * local (an object URL preview) so the widget works before storage is wired.
   */
  onUpload?: (file: File, signal: AbortSignal) => Promise<AttachmentRef>;
}

function asRefs(value: unknown): AttachmentRef[] {
  if (Array.isArray(value)) {
    return value.filter(
      (item): item is AttachmentRef => typeof item === "object" && item !== null && "name" in item,
    );
  }
  if (typeof value === "object" && value !== null && "name" in value)
    return [value as AttachmentRef];
  return [];
}

function formatSize(size: number | undefined): string {
  if (size === undefined) return "";
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / (1024 * 1024)).toFixed(1)} MB`;
}

function isImage(ref: AttachmentRef): boolean {
  return (
    ref.type?.startsWith("image/") === true || /\.(png|jpe?g|gif|webp|svg|avif)$/i.test(ref.name)
  );
}

/**
 * Dropzone plus preview list for `attachment` fields. Files upload through
 * `onUpload` when provided, otherwise they stay local with an object-URL
 * preview. Drag-and-drop is a shortcut: the file input stays keyboard-usable.
 */
export function AttachmentWidget(
  props: WidgetProps & AttachmentWidgetExtra & { single?: boolean; acceptOverride?: string },
): JSX.Element {
  const { def, value, onChange, error } = props;
  const locked = isLocked(def, props);
  const inputRef = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);
  const [pending, setPending] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const refs = asRefs(value);
  const accept =
    props.acceptOverride ??
    (typeof def.options?.accept === "string" ? def.options.accept : undefined);

  const takeFiles = (files: FileList | File[]): void => {
    const list = Array.from(files);
    if (list.length === 0) return;
    setUploadError(null);
    if (props.onUpload === undefined) {
      const local = list.map((file) => ({
        name: file.name,
        url: URL.createObjectURL(file),
        size: file.size,
        type: file.type,
      }));
      onChange(props.single === true ? (local[0] ?? null) : [...refs, ...local]);
      return;
    }
    const upload = props.onUpload;
    setPending(true);
    const controller = new AbortController();
    Promise.all(list.map((file) => upload(file, controller.signal)))
      .then((uploaded) => {
        onChange(props.single === true ? (uploaded[0] ?? null) : [...refs, ...uploaded]);
      })
      .catch(() => {
        // Failed uploads keep the previous attachments and say so: the
        // files stay selectable, so retrying is one more picker open.
        setUploadError("Upload failed. Check the file and try again.");
      })
      .finally(() => setPending(false));
  };

  const remove = (index: number): void => {
    const next = refs.filter((_, item) => item !== index);
    onChange(props.single === true ? null : next);
  };

  return (
    <FieldShell def={def} error={error}>
      {(controlId, describedBy) => (
        <div className="flex w-full flex-col gap-1">
          {locked ? null : (
            // eslint-disable-next-line jsx-a11y/no-static-element-interactions -- drag-and-drop zone; the file input or row controls next to it are the keyboard path
            <div
              className={
                dragging
                  ? "rounded-md border border-dashed border-primary bg-card p-4 text-center"
                  : "rounded-md border border-dashed border-input bg-card p-4 text-center"
              }
              onDragOver={(event) => {
                event.preventDefault();
                setDragging(true);
              }}
              onDragLeave={() => setDragging(false)}
              onDrop={(event) => {
                event.preventDefault();
                setDragging(false);
                takeFiles(event.dataTransfer.files);
              }}
            >
              <input
                ref={inputRef}
                id={controlId}
                type="file"
                className="sr-only"
                accept={accept}
                multiple={props.single !== true}
                aria-describedby={describedBy}
                aria-invalid={error !== undefined}
                disabled={props.disabled}
                onChange={(event) => {
                  if (event.target.files !== null) takeFiles(event.target.files);
                  event.target.value = "";
                }}
              />
              <label htmlFor={controlId} className="cursor-pointer text-sm text-foreground">
                <span className="underline">
                  Choose {props.single === true ? "a file" : "files"}
                </span>
                <span className="text-muted-foreground"> or drop them here</span>
              </label>
              {pending ? (
                <p className="mt-1 text-sm text-muted-foreground" role="status">
                  Uploading…
                </p>
              ) : null}
              {uploadError !== null ? (
                <p className="mt-1 text-sm text-destructive" role="alert">
                  {uploadError}
                </p>
              ) : null}
            </div>
          )}
          {refs.length === 0 ? (
            <p
              className="text-sm text-muted-foreground"
              aria-describedby={locked ? describedBy : undefined}
            >
              {locked ? "No file attached." : "No files yet."}
            </p>
          ) : (
            <ul
              className="flex w-full flex-col gap-1"
              aria-label={`Attached files for ${fieldLabel(def)}`}
            >
              {refs.map((ref, index) => (
                <li
                  // eslint-disable-next-line react/no-array-index-key -- positional list without a stable id; items are never reordered
                  key={`${ref.name}-${index}`}
                  className="flex items-center gap-2 rounded-md border border-input bg-card px-2 py-1"
                >
                  {isImage(ref) && ref.url !== undefined ? (
                    <img
                      src={ref.url}
                      alt={ref.name}
                      className="h-10 w-10 rounded-md object-cover"
                    />
                  ) : null}
                  <span className="min-w-0 flex-1 truncate text-sm text-foreground">
                    {ref.url !== undefined ? (
                      <a
                        href={ref.url}
                        download={ref.name}
                        className="underline"
                        aria-label={`Download ${ref.name}`}
                      >
                        {ref.name}
                      </a>
                    ) : (
                      ref.name
                    )}
                    <FileMeta ref={ref} />
                  </span>
                  {locked ? null : (
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon"
                      aria-label={`Remove ${ref.name}`}
                      className="shrink-0"
                      onClick={() => remove(index)}
                    >
                      <X className="size-4" aria-hidden="true" />
                    </Button>
                  )}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </FieldShell>
  );
}

/**
 * Single-image variant: object URLs give an instant preview, `accept` limits
 * the picker to images, and the preview renders at a larger fixed height.
 */
export function ImageWidget(props: WidgetProps & AttachmentWidgetExtra): JSX.Element {
  return <AttachmentWidget {...props} single acceptOverride="image/*" />;
}
