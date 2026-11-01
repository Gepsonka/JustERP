import type { JSX } from "react";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Printer } from "lucide-react";
import { Badge, Card, CardContent, CardHeader, CardTitle } from "@justerp/ui";
import { createPrintingClient, type PrintFormat } from "./printingApi.js";

/**
 * Print format list (`/printing/formats`, issue #51): every format the
 * caller may read, linking into the editor. Creation happens through
 * the generic metadata UI or the API; this page stays a read surface.
 */
export function PrintFormatList(): JSX.Element {
  const [formats, setFormats] = useState<PrintFormat[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    async function load(): Promise<void> {
      try {
        const rows = await createPrintingClient().listFormats("", true);
        if (!cancelled) setFormats(rows);
      } catch (caught) {
        if (!cancelled) setError(caught instanceof Error ? caught.message : "Load failed");
      }
    }
    void load();
    return () => {
      cancelled = true;
    };
  }, []);

  if (error !== null) return <p role="alert">{error}</p>;
  if (formats === null) return <p role="status">Loading print formats…</p>;

  return (
    <div className="flex flex-col gap-4">
      <h1 className="flex items-center gap-2 text-xl font-semibold">
        <Printer size={20} aria-hidden /> Print Formats
      </h1>
      {formats.length === 0 ? (
        <p className="text-muted-foreground text-sm">No print formats yet.</p>
      ) : (
        <Card>
          <CardHeader>
            <CardTitle>All formats</CardTitle>
          </CardHeader>
          <CardContent>
            <ul className="flex flex-col gap-2">
              {formats.map((format) => (
                <li key={format.id} className="flex flex-wrap items-center gap-2">
                  <Link to={`/printing/formats/${format.id}`} className="underline">
                    {format.title}
                  </Link>
                  <span className="text-muted-foreground text-sm">{format.entity}</span>
                  {format.is_default ? <Badge variant="secondary">Default</Badge> : null}
                  {format.is_system ? <Badge variant="outline">Module</Badge> : null}
                  {format.disabled ? <Badge variant="destructive">Disabled</Badge> : null}
                </li>
              ))}
            </ul>
          </CardContent>
        </Card>
      )}
    </div>
  );
}
