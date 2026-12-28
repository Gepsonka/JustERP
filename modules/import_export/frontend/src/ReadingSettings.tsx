/**
 * How the file writes its numbers and dates (issue #546): the suggested way,
 * which the person can change, and a few values as written and as read. Only
 * the person can tell whether `1,234` is a thousand, so they see what it becomes.
 */
import { useI18n } from "@justerp/engine";
import { Label, Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@justerp/ui";
import { Loader2 } from "lucide-react";
import type { JSX } from "react";
import type {
  ChosenWriting,
  DateOrder,
  DecimalSign,
  FileReading,
  WritingSetting,
} from "./transferApi.js";

const NUMBER_WAYS: { value: DecimalSign; text: string }[] = [
  { value: ",", text: "import_export.import.reading.comma" },
  { value: ".", text: "import_export.import.reading.point" },
];
const DATE_WAYS: { value: DateOrder; text: string }[] = [
  { value: "ymd", text: "import_export.import.reading.ymd" },
  { value: "dmy", text: "import_export.import.reading.dmy" },
  { value: "mdy", text: "import_export.import.reading.mdy" },
];

export interface ReadingSettingsProps {
  reading: FileReading;
  /** What the person chose, which `reading` follows once the server has read the file again. */
  chosen: ChosenWriting;
  state: "read" | "loading" | "failed";
  onChoose: (chosen: Partial<ChosenWriting>) => void;
}

export function ReadingSettings({
  reading,
  chosen,
  state,
  onChoose,
}: ReadingSettingsProps): JSX.Element | null {
  const { t } = useI18n();
  // No setting helps against a contradiction, and it is not the reason that a value can't be read.
  const helps = reading.contradictions.length === 0;
  if (reading.columns.length === 0) return null;
  return (
    <section aria-labelledby="import-reading" className="flex flex-col gap-3">
      <h3 id="import-reading" className="text-sm font-medium">
        {t("import_export.import.reading.title")}
      </h3>
      {reading.contradictions.map((contradiction) => (
        <p key={contradiction} role="alert" className="text-sm text-destructive">
          {contradiction}
        </p>
      ))}
      {helps && reading.decimal_sign.matters ? (
        <WaySelect
          id="import-decimal-sign"
          label={t("import_export.import.reading.numbers")}
          setting={reading.decimal_sign}
          chosen={chosen.decimalSign}
          state={state}
          ways={NUMBER_WAYS}
          onChoose={(decimalSign) => onChoose({ decimalSign })}
        />
      ) : null}
      {helps && reading.date_order.matters ? (
        <WaySelect
          id="import-date-order"
          label={t("import_export.import.reading.dates")}
          setting={reading.date_order}
          chosen={chosen.dateOrder}
          state={state}
          ways={DATE_WAYS}
          onChoose={(dateOrder) => onChoose({ dateOrder })}
        />
      ) : null}
      {helps && reading.hint !== null ? (
        <p role="note" className="text-sm">
          {reading.hint}
        </p>
      ) : null}
      <p
        role="status"
        className="flex items-center gap-2 text-sm text-muted-foreground empty:hidden"
      >
        {state === "loading" ? (
          <>
            <Loader2 className="size-4 animate-spin" aria-hidden="true" />
            {t("import_export.import.reading")}
          </>
        ) : null}
      </p>
      {helps && reading.time_zone !== null ? (
        <p className="text-sm text-muted-foreground">
          {t("import_export.import.reading.time_zone", {
            zone: reading.time_zone.replaceAll("_", " "),
          })}
        </p>
      ) : null}
      {helps && state === "read" ? <Samples columns={reading.columns} /> : null}
    </section>
  );
}

function WaySelect<Way extends string>({
  id,
  label,
  setting,
  chosen,
  state,
  ways,
  onChoose,
}: {
  id: string;
  label: string;
  setting: WritingSetting<Way>;
  chosen: Way | null;
  state: ReadingSettingsProps["state"];
  ways: { value: Way; text: string }[];
  onChoose: (way: Way) => void;
}): JSX.Element {
  const { t } = useI18n();
  const value = chosen ?? setting.value;
  // What the last answer says about this setting; it is not about a choice made since.
  const problem = state === "read" ? setting.problem : null;
  const source = chosen === null && setting.source !== "chosen" ? setting.source : null;
  const wrong = value === null || problem !== null;
  const note = problem ?? (source === null ? null : t(SOURCE_TEXT[source]));
  return (
    <div className="flex flex-col gap-1.5">
      <Label htmlFor={id}>{label}</Label>
      <Select
        value={value ?? ""}
        onValueChange={(picked) => {
          const way = ways.find((known) => known.value === picked);
          if (way !== undefined) onChoose(way.value);
        }}
      >
        <SelectTrigger
          id={id}
          aria-invalid={wrong}
          aria-describedby={note === null ? undefined : `${id}-note`}
        >
          <SelectValue placeholder={t("import_export.import.reading.choose")} />
        </SelectTrigger>
        <SelectContent>
          {ways.map((way) => (
            <SelectItem key={way.value} value={way.value}>
              {t(way.text)}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      {note === null ? null : (
        <p
          id={`${id}-note`}
          role={problem === null ? undefined : "alert"}
          className={wrong ? "text-sm text-destructive" : "text-sm text-muted-foreground"}
        >
          {note}
        </p>
      )}
    </div>
  );
}

const SOURCE_TEXT = {
  file: "import_export.import.reading.from_file",
  language: "import_export.import.reading.from_language",
  undecided: "import_export.import.reading.undecided",
} as const;

function Samples({ columns }: { columns: FileReading["columns"] }): JSX.Element {
  const { t } = useI18n();
  return (
    <table className="w-full table-fixed text-sm" aria-labelledby="import-reading">
      <thead className="text-left text-muted-foreground">
        <tr>
          <th scope="col" className="pb-1 font-normal">
            {t("import_export.import.reading.as_written")}
          </th>
          <th scope="col" className="pb-1 font-normal">
            {t("import_export.import.reading.as_read")}
          </th>
        </tr>
      </thead>
      {columns
        .filter(({ values }) => values.length > 0)
        .map(({ column, values }) => (
          <tbody key={column} className="border-t">
            <tr>
              <th scope="rowgroup" colSpan={2} className="pt-1 text-left font-medium break-words">
                {column}
              </th>
            </tr>
            {values.map(({ row, written, read, note }) => (
              <tr key={row} className="align-top">
                <td className="pr-2 break-words tabular-nums">{written}</td>
                <td
                  className={
                    read === null ? "break-words text-destructive" : "break-words tabular-nums"
                  }
                >
                  {read ?? t("import_export.import.reading.unreadable")}
                  {note === undefined ? null : (
                    <span className="block text-muted-foreground">{note}</span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        ))}
    </table>
  );
}
