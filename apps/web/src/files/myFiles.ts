/** The finished files of the signed-in person, whatever module made them. */
import { callModuleRoute, fetchModuleRoute, readModuleFile } from "@justerp/engine";

const PATH = "/api/v1/my-files";

export type FileState = "waiting" | "ready" | "failed" | "expired";

/** One file; `module` and `id` name it in the other requests. */
export interface MyFile {
  module: string;
  id: string;
  made_at: string;
  kind: string;
  state: FileState;
  record_type: string | null;
  name: string | null;
  format: string | null;
  available_until: string | null;
  problem: string | null;
  repeatable: boolean;
}

export interface MyFilesPage {
  items: MyFile[];
  next_cursor: string | null;
  /** The files of a module could not be read, so some may be missing. */
  incomplete: boolean;
}

export const myFilesKey = ["my-files"] as const;

const pathOf = (file: MyFile): string => `${PATH}/${encodeURIComponent(file.module)}/${file.id}`;

export function listMyFiles(cursor: string | null, signal?: AbortSignal): Promise<MyFilesPage> {
  const query = cursor === null ? "" : `?cursor=${encodeURIComponent(cursor)}`;
  return callModuleRoute<MyFilesPage>(`${PATH}${query}`, { signal });
}

export async function repeatMyFile(file: MyFile): Promise<void> {
  await fetchModuleRoute(`${pathOf(file)}/repeat`, { method: "POST" });
}

/** Save the file: the answer is the file itself, or a link to where it is stored. */
export async function downloadMyFile(file: MyFile): Promise<void> {
  const response = await fetchModuleRoute(`${pathOf(file)}/download`);
  if (!response.headers.has("content-disposition")) {
    const { url } = (await response.json()) as { url: string };
    save(url, "");
    return;
  }
  const { blob, filename } = await readModuleFile(response);
  const url = URL.createObjectURL(blob);
  save(url, filename);
  // Not at once: some browsers read the blob only after the click.
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

/** The storage names a linked file itself, so `name` may be empty. */
function save(url: string, name: string): void {
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.rel = "noopener";
  if (name !== "") anchor.download = name;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
}
