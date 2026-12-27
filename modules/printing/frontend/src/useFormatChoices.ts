import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { createPrintingClient, type FormatChoice } from "./printingApi.js";

export const printingKeys = {
  all: ["printing"] as const,
  choices: (entity: string, documentId?: string) =>
    [...printingKeys.all, "choices", entity, documentId ?? null] as const,
  preview: (formatId: string, documentId: string) =>
    [...printingKeys.all, "preview", formatId, documentId] as const,
};

export interface FormatChoices {
  /** Empty while loading, without the print right and without a format. */
  formats: FormatChoice[];
  chosen: FormatChoice | undefined;
  choose: (id: string) => void;
}

/** The formats a person can print with; the default one is chosen at first. */
export function useFormatChoices(entity: string, documentId?: string): FormatChoices {
  const [wanted, choose] = useState<string | null>(null);
  const choices = useQuery({
    queryKey: printingKeys.choices(entity, documentId),
    queryFn: ({ signal }) => createPrintingClient().formatChoices(entity, documentId, signal),
    staleTime: 60_000,
    retry: false,
  });
  const formats = choices.data ?? [];
  return { formats, chosen: formats.find((item) => item.id === wanted) ?? formats[0], choose };
}
