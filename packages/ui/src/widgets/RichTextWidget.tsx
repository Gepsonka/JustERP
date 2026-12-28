import { type WidgetProps, fieldLabel } from "@justerp/engine";
import type { JSX, ReactNode } from "react";
import { cn } from "../cn.js";
import { Textarea } from "../components/ui/textarea.js";
import { FieldShell, READ_ONLY_CLASSES, errorClass, isReadOnly } from "./field.js";

const ALLOWED_TAGS = new Set(["p", "br", "b", "i", "u", "strong", "em", "ul", "ol", "li"]);

interface TextToken {
  kind: "text";
  text: string;
}

interface TagToken {
  kind: "open" | "close";
  name: string;
}

type Token = TextToken | TagToken;

/** Split HTML into text and tag tokens. Attributes never survive tokenizing. */
function tokenize(html: string): Token[] {
  const tokens: Token[] = [];
  let index = 0;
  while (index < html.length) {
    const open = html.indexOf("<", index);
    if (open === -1) {
      tokens.push({ kind: "text", text: html.slice(index) });
      break;
    }
    if (open > index) tokens.push({ kind: "text", text: html.slice(index, open) });
    const close = html.indexOf(">", open + 1);
    if (close === -1) {
      tokens.push({ kind: "text", text: html.slice(open) });
      break;
    }
    const raw = html
      .slice(open + 1, close)
      .trim()
      .toLowerCase();
    const closing = raw.startsWith("/");
    const name = (closing ? raw.slice(1) : raw).split(/\s/)[0] ?? "";
    if (name.length > 0 && ALLOWED_TAGS.has(name)) {
      tokens.push(closing ? { kind: "close", name } : { kind: "open", name });
    }
    index = close + 1;
  }
  return tokens;
}

/**
 * Render sanitized rich text as React elements instead of raw HTML, so no
 * `dangerouslySetInnerHTML` is needed. Only the allowlisted inline tags
 * become elements; everything else (including disallowed tags, comments and
 * attributes) renders as inert text.
 */
export function renderRichText(html: string): ReactNode[] {
  const root: ReactNode[] = [];
  const stack: { name: string; children: ReactNode[] }[] = [];
  const push = (node: ReactNode): void => {
    const parent = stack[stack.length - 1];
    if (parent === undefined) root.push(node);
    else parent.children.push(node);
  };
  for (const token of tokenize(html)) {
    if (token.kind === "text") {
      push(token.text);
    } else if (token.kind === "open") {
      if (token.name === "br") push(<br key={root.length + stack.length} />);
      else stack.push({ name: token.name, children: [] });
    } else {
      const open = stack.pop();
      if (open?.name !== token.name) continue;
      const key = `${open.name}-${root.length}-${stack.length}`;
      const kids = open.children;
      if (open.name === "p") push(<p key={key}>{kids}</p>);
      else if (open.name === "b" || open.name === "strong") push(<strong key={key}>{kids}</strong>);
      else if (open.name === "i" || open.name === "em") push(<em key={key}>{kids}</em>);
      else if (open.name === "u") push(<u key={key}>{kids}</u>);
      else if (open.name === "ul") push(<ul key={key}>{kids}</ul>);
      else if (open.name === "ol") push(<ol key={key}>{kids}</ol>);
      else push(<li key={key}>{kids}</li>);
    }
  }
  while (stack.length > 0) {
    const open = stack.pop();
    if (open !== undefined) push(open.children);
  }
  return root;
}

/**
 * Rich text (`rich_text`): plain textarea for editing (the documented Phase 1
 * default; a full editor can replace this widget per field), sanitized
 * read-only preview when locked.
 */
export function RichTextWidget(props: WidgetProps): JSX.Element {
  const { def, value, onChange, error } = props;
  const text = typeof value === "string" ? value : "";
  return (
    <FieldShell def={def} error={error}>
      {(controlId, describedBy) =>
        isReadOnly(def, props) ? (
          <div
            id={controlId}
            role="textbox"
            aria-label={fieldLabel(def)}
            aria-readonly="true"
            aria-multiline="true"
            aria-describedby={describedBy}
            tabIndex={0}
            className={cn(
              "min-h-16 w-full rounded-md border border-input px-3 py-2 text-sm text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background",
              READ_ONLY_CLASSES,
            )}
          >
            {renderRichText(text)}
          </div>
        ) : (
          <Textarea
            id={controlId}
            rows={4}
            className={errorClass(error)}
            value={text}
            aria-invalid={error !== undefined}
            aria-describedby={describedBy}
            disabled={props.disabled}
            onChange={(event) => onChange(event.target.value === "" ? null : event.target.value)}
          />
        )
      }
    </FieldShell>
  );
}
