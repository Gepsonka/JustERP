import { Info } from "lucide-react";
import { type JSX, useId } from "react";

/**
 * What a record still lacks, above its form. Hints stop nobody, so they look
 * unlike an error and are no alert. Without a hint nothing shows.
 */
export function Hints({ title, hints }: { title: string; hints: string[] }): JSX.Element | null {
  const titleId = useId();
  if (hints.length === 0) return null;
  return (
    <section
      aria-labelledby={titleId}
      className="mb-4 flex gap-3 rounded-lg border bg-card p-4 text-sm"
    >
      <Info className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
      <div className="flex min-w-0 flex-col gap-1">
        <h2 id={titleId} className="font-medium">
          {title}
        </h2>
        <ul className="flex list-disc flex-col gap-1 ps-4 text-muted-foreground">
          {hints.map((hint) => (
            <li key={hint}>{hint}</li>
          ))}
        </ul>
      </div>
    </section>
  );
}
