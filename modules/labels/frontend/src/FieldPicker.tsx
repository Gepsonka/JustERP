/** An expression with a searchable list of the fields a label can show. */
import { useI18n } from "@justerp/engine";
import {
  Button,
  Command,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
  DataWidget,
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@justerp/ui";
import { ListTree } from "lucide-react";
import { useState, type JSX } from "react";
import type { FieldOption } from "./labelsApi.js";

export interface FieldPickerProps {
  label: string;
  value: string;
  fields: FieldOption[];
  onChange: (value: string) => void;
  help?: string;
  required?: boolean;
}

export function FieldPicker({
  label,
  value,
  fields,
  onChange,
  help,
  required = false,
}: FieldPickerProps): JSX.Element {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const chosen = fields.find((field) => field.path === value)?.label;
  return (
    <div className="flex items-start gap-2">
      <DataWidget
        def={{
          name: "value",
          type: "data",
          label,
          required,
          options: { help: chosen ?? help ?? t("labels.editor.value_help") },
        }}
        value={value}
        onChange={(next) => onChange(typeof next === "string" ? next : "")}
      />
      <Popover open={open} onOpenChange={setOpen}>
        <PopoverTrigger asChild>
          <Button
            type="button"
            variant="outline"
            size="icon"
            className="mt-6 shrink-0"
            aria-label={t("labels.editor.choose_field", { label })}
          >
            <ListTree className="size-4" aria-hidden="true" />
          </Button>
        </PopoverTrigger>
        <PopoverContent className="w-80 p-0" align="end">
          <Command>
            <CommandInput placeholder={t("labels.editor.search_field")} />
            <CommandList>
              <CommandEmpty>{t("labels.editor.no_field")}</CommandEmpty>
              <CommandGroup>
                {fields.map((field) => (
                  <CommandItem
                    key={field.path}
                    value={`${field.label} ${field.path}`}
                    onSelect={() => {
                      onChange(field.path);
                      setOpen(false);
                    }}
                  >
                    {field.label}
                  </CommandItem>
                ))}
              </CommandGroup>
            </CommandList>
          </Command>
        </PopoverContent>
      </Popover>
    </div>
  );
}
