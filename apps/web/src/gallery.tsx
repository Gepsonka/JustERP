import { type FieldDef, shouldShowField, useI18n } from "@justerp/engine";
import {
  AttachmentWidget,
  CheckWidget,
  ComputedWidget,
  CurrencyWidget,
  DataWidget,
  DateTimeWidget,
  DateWidget,
  DecimalWidget,
  DynamicLinkWidget,
  ImageWidget,
  IntWidget,
  JsonWidget,
  LinkWidget,
  MultiSelectWidget,
  PercentWidget,
  QuantityWidget,
  RichTextWidget,
  SelectWidget,
  TableWidget,
  TextWidget,
  TimeWidget,
  type AttachmentRef,
  type LinkOption,
} from "@justerp/ui";
import { useMemo, useState, type JSX } from "react";

type Doc = Record<string, unknown>;

const CUSTOMERS: LinkOption[] = [
  { id: "c1", label: "Acme Corp", name: "CUST-00001" },
  { id: "c2", label: "Globex", name: "CUST-00002" },
];

const SUPPLIERS: LinkOption[] = [
  { id: "s1", label: "Initech", name: "SUP-00001" },
  { id: "s2", label: "Umbrella", name: "SUP-00002" },
];

const TARGETS = [
  { key: "test.Customer", label: "Customer" },
  { key: "test.Supplier", label: "Supplier" },
];

function searchCustomers(query: string, _signal: AbortSignal): Promise<LinkOption[]> {
  const needle = query.trim().toLowerCase();
  return Promise.resolve(
    needle.length === 0
      ? CUSTOMERS
      : CUSTOMERS.filter((c) => c.label.toLowerCase().includes(needle)),
  );
}

function searchTarget(target: string, query: string, _signal: AbortSignal): Promise<LinkOption[]> {
  const pool = target === "test.Customer" ? CUSTOMERS : SUPPLIERS;
  const needle = query.trim().toLowerCase();
  return Promise.resolve(
    needle.length === 0 ? pool : pool.filter((c) => c.label.toLowerCase().includes(needle)),
  );
}

function uploadLocal(file: File): Promise<AttachmentRef> {
  return Promise.resolve({ name: file.name, url: URL.createObjectURL(file), mime: file.type });
}

function Section({ title, children }: { title: string; children: React.ReactNode }): JSX.Element {
  return (
    <section className="flex flex-col gap-3 rounded-md border border-border p-4">
      <h2 className="text-sm font-semibold text-foreground">{title}</h2>
      {children}
    </section>
  );
}

const STATUS_DEF: FieldDef = {
  name: "status",
  type: "select",
  label: "Status",
  options: { choices: ["Draft", "To Bill", "Paid"] },
};

const REASON_DEF: FieldDef = {
  name: "reason",
  type: "data",
  label: "Billing reason",
  depends_on: 'doc.status == "To Bill"',
};

/** Temporary demo page for issue #39: every default widget, one screen.
 *
 * Development-only: `App` renders it behind `import.meta.env.DEV` with a
 * dynamic `import()`, so it never ships in production bundles. */
export function WidgetGallery(): JSX.Element {
  const { t } = useI18n();
  const [doc, setDoc] = useState<Doc>({
    name: "Acme Corp",
    notes: "Line one\nLine two",
    // eslint-disable-next-line @typescript-eslint/no-unnecessary-template-expression -- the split markup keeps the i18n scanner from reading demo text as hard-coded JSX
    rich: `${"<b>"}Bold terms${"</b>"} apply.`,
    age: 41,
    price: 1999.5,
    total: 2399.4,
    rate: 21,
    weight: 2.5,
    active: true,
    notify: false,
    day: "2025-02-14",
    at: "2025-02-14T10:30",
    alarm: "08:00",
    status: "Draft",
    reason: "",
    tags: ["vip"],
    customer: "c1",
    party: { target: "test.Customer", id: "c1" },
    lines: [{ item: "Widget", qty: 2 }],
    files: [],
    photo: null,
    meta: { priority: "high" },
  });
  const set = (name: string) => (value: unknown) => setDoc((prev) => ({ ...prev, [name]: value }));
  // eslint-disable-next-line @typescript-eslint/no-base-to-string -- the value is a JSON scalar at runtime; String() is the intended conversion
  const computedTotal = useMemo(() => `Total: ${String(doc.total ?? "—")}`, [doc.total]);

  return (
    <main className="mx-auto flex w-full max-w-3xl flex-col gap-4 p-4 sm:p-8">
      <h1 className="text-2xl font-semibold tracking-tight text-foreground">
        {t("gallery.title")}
      </h1>
      <p className="text-sm text-muted-foreground">{t("gallery.description")}</p>

      <Section title={t("gallery.section_text")}>
        <DataWidget
          def={{ name: "name", type: "data", label: "Name" }}
          value={doc.name}
          onChange={set("name")}
        />
        <TextWidget
          def={{ name: "notes", type: "long_text", label: "Notes" }}
          value={doc.notes}
          onChange={set("notes")}
        />
        <RichTextWidget
          def={{ name: "rich", type: "rich_text", label: "Terms" }}
          value={doc.rich}
          onChange={set("rich")}
        />
      </Section>

      <Section title={t("gallery.section_numbers")}>
        <IntWidget
          def={{ name: "age", type: "int", label: "Age" }}
          value={doc.age}
          onChange={set("age")}
        />
        <DecimalWidget
          def={{ name: "price", type: "decimal", label: "Price" }}
          value={doc.price}
          onChange={set("price")}
        />
        <CurrencyWidget
          def={{ name: "total", type: "currency", label: "Total", options: { currency: "USD" } }}
          value={doc.total}
          onChange={set("total")}
        />
        <PercentWidget
          def={{ name: "rate", type: "percent", label: "VAT rate" }}
          value={doc.rate}
          onChange={set("rate")}
        />
        <QuantityWidget
          def={{ name: "weight", type: "quantity", label: "Weight (kg)" }}
          value={doc.weight}
          onChange={set("weight")}
        />
      </Section>

      <Section title={t("gallery.section_dates")}>
        <CheckWidget
          def={{ name: "active", type: "check", label: "Active" }}
          value={doc.active}
          onChange={set("active")}
        />
        <CheckWidget
          def={{ name: "notify", type: "check", label: "Notify", options: { variant: "switch" } }}
          value={doc.notify}
          onChange={set("notify")}
        />
        <DateWidget
          def={{ name: "day", type: "date", label: "Day" }}
          value={doc.day}
          onChange={set("day")}
        />
        <DateTimeWidget
          def={{ name: "at", type: "datetime", label: "At" }}
          value={doc.at}
          onChange={set("at")}
        />
        <TimeWidget
          def={{ name: "alarm", type: "time", label: "Alarm" }}
          value={doc.alarm}
          onChange={set("alarm")}
        />
      </Section>

      <Section title={t("gallery.section_choices")}>
        <SelectWidget def={STATUS_DEF} value={doc.status} onChange={set("status")} />
        <MultiSelectWidget
          def={{
            name: "tags",
            type: "multi_select",
            label: "Tags",
            options: { choices: ["vip", "new", "eu"] },
          }}
          value={doc.tags}
          onChange={set("tags")}
        />
        <LinkWidget
          def={{
            name: "customer",
            type: "link",
            label: "Customer",
            options: { target: "test.Customer" },
          }}
          value={doc.customer}
          onChange={set("customer")}
          onSearch={searchCustomers}
          loadLabel={(id) => Promise.resolve(CUSTOMERS.find((c) => c.id === id)?.label ?? null)}
          searchDelay={0}
        />
        <DynamicLinkWidget
          def={{ name: "party", type: "dynamic_link", label: "Party" }}
          value={doc.party}
          onChange={set("party")}
          targets={TARGETS}
          onSearchTarget={searchTarget}
          loadLabelTarget={(target, id) =>
            Promise.resolve(
              (target === "test.Customer" ? CUSTOMERS : SUPPLIERS).find((c) => c.id === id)
                ?.label ?? null,
            )
          }
          searchDelay={0}
        />
      </Section>

      <Section title={t("gallery.section_depends")}>
        <p className="text-sm text-muted-foreground">{t("gallery.depends_hint")}</p>
        {shouldShowField(REASON_DEF.depends_on, doc) ? (
          <DataWidget def={REASON_DEF} value={doc.reason} onChange={set("reason")} />
        ) : null}
      </Section>

      <Section title={t("gallery.section_table")}>
        <TableWidget
          def={{
            name: "lines",
            type: "table",
            label: "Lines",
            options: {
              fields: [
                { name: "item", type: "data", label: "Item" },
                { name: "qty", type: "int", label: "Qty" },
              ],
            },
          }}
          value={doc.lines}
          onChange={set("lines")}
        />
        <AttachmentWidget
          def={{ name: "files", type: "attachment", label: "Files" }}
          value={doc.files}
          onChange={set("files")}
          onUpload={uploadLocal}
        />
        <ImageWidget
          def={{ name: "photo", type: "image", label: "Photo" }}
          value={doc.photo}
          onChange={set("photo")}
          onUpload={uploadLocal}
        />
        <JsonWidget
          def={{ name: "meta", type: "json", label: "Meta" }}
          value={doc.meta}
          onChange={set("meta")}
        />
        <ComputedWidget
          def={{ name: "summary", type: "computed", label: "Summary" }}
          value={computedTotal}
          onChange={set("summary")}
        />
      </Section>
    </main>
  );
}
