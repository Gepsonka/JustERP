/** The finished files of the signed-in person, whatever module made them. */
import {
  callModuleRoute,
  fetchModuleRoute,
  readModuleFile,
  saveFile,
  saveLink,
} from "@justerp/engine";

const PATH = "/api/v1/my-files";

export type FileState = "waiting" | "ready" | "failed" | "expired";

/** One file; `module` and `id` name it in the other requests. */
export interface MyFile {
  module: string;
  id: string;
  made_at: string;
  kind: string;
  state: FileState;
  entity_key: string | null;
  /** The name of the record type on the person's screens. */
  record_type: string | null;
  /** The one record it shows, if the person may read it. */
  document_id: string | null;
  name: string | null;
  format: string | null;
  available_until: string | null;
  problem: string | null;
  /** What to know about a finished file, for example that it was cut off. */
  note: string | null;
  repeatable: boolean;
}

export interface MyFilesPage {
  items: MyFile[];
  next_cursor: string | null;
  /** The files of a module could not be read, so some may be missing. */
  incomplete: boolean;
}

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
    const { url } = (await response.json()) as { url?: string };
    if (url === undefined) throw new Error("The answer has neither a file nor a link");
    saveLink(url);
    return;
  }
  const { blob, filename } = await readModuleFile(response);
  saveFile(blob, filename);
}
