import type { CompiledView, EntityMeta } from "@justerp/engine";

/** Compiled `test.Customer` metadata mirroring a sample entity (neutral test fixture). */
export const customerMeta: EntityMeta = {
  key: "test.Customer",
  module: "test",
  table: "test.customer",
  label: "Customer",
  title_field: "customer_name",
  search_fields: ["customer_name"],
  metadata_version: 1,
  fields: [
    {
      name: "customer_name",
      type: "data",
      label: "Customer name",
      required: true,
      in_list_view: true,
      in_filter: true,
    },
    { name: "email", type: "data", label: "Email", in_list_view: true },
    { name: "phone", type: "data", label: "Phone" },
    {
      name: "status",
      type: "select",
      label: "Status",
      default: "Lead",
      in_list_view: true,
      in_filter: true,
      options: { choices: ["Lead", "Active", "Inactive"] },
    },
    { name: "notes", type: "text", label: "Notes" },
  ],
  views: {},
};

export const customerFormView: CompiledView = {
  key: "test.Customer.form",
  view_type: "form",
  layout: [
    {
      tab: { id: "tab_details", label: "Details" },
      children: [
        {
          section: { id: "sec_main", label: "Main", columns: 2 },
          children: [
            { field: { id: "f_customer_name", field: "customer_name" } },
            { field: { id: "f_email", field: "email" } },
            { field: { id: "f_phone", field: "phone" } },
            { field: { id: "f_status", field: "status" } },
          ],
        },
        {
          section: { id: "sec_notes", label: "Notes", columns: 1 },
          children: [{ field: { id: "f_notes", field: "notes" } }],
        },
      ],
    },
  ],
};

export const customerListView: CompiledView = {
  key: "test.Customer.list",
  view_type: "list",
  layout: [
    {
      table: {
        id: "tbl_customers",
        default_sort_field: "modified_at",
        default_sort_direction: "desc",
      },
      children: [
        { column: { id: "c_customer_name", field: "customer_name" } },
        { column: { id: "c_email", field: "email" } },
        { column: { id: "c_status", field: "status" } },
      ],
    },
  ],
};

/** Minimal `core.Company` metadata so login-default tests serve a real core entity. */
export const companyMeta: EntityMeta = {
  key: "core.Company",
  module: "core",
  table: "core.company",
  label: "Company",
  title_field: "company_name",
  search_fields: ["company_name"],
  metadata_version: 1,
  fields: [
    {
      name: "company_name",
      type: "data",
      label: "Company name",
      required: true,
      in_list_view: true,
      in_filter: true,
    },
  ],
  views: {},
};

export const companyRecords: Record<string, unknown>[] = [
  {
    id: "rec-1",
    name: "COMP-00001",
    company_name: "Acme",
    version: 1,
  },
];

export const customerRecords: Record<string, unknown>[] = [
  {
    id: "rec-1",
    name: "CUST-00001",
    customer_name: "Acme",
    email: "acme@example.com",
    status: "Active",
    version: 2,
  },
  {
    id: "rec-2",
    name: "CUST-00002",
    customer_name: "Globex",
    email: "globex@example.com",
    status: "Lead",
    version: 1,
  },
];

/**
 * Neutral singleton settings fixtures (issue #180): the platform suite is
 * going module-agnostic, so new settings tests use `test.Settings` —
 * never `crm.*`. Mirrors the compiled shape (`singleton: true`).
 */
export const settingsMeta: EntityMeta = {
  key: "test.Settings",
  module: "test",
  table: "test.settings",
  label: "Settings",
  singleton: true,
  title_field: "mode",
  search_fields: ["mode"],
  metadata_version: 1,
  fields: [
    {
      name: "mode",
      type: "select",
      label: "Mode",
      default: "auto",
      options: { choices: ["auto", "manual"] },
    },
    { name: "sender", type: "data", label: "Sender" },
  ],
  views: {},
};

export const settingsFormView: CompiledView = {
  key: "test.Settings.form",
  view_type: "form",
  layout: [
    {
      section: { id: "sec_main", label: "Main", columns: 2 },
      children: [
        { field: { id: "f_mode", field: "mode" } },
        { field: { id: "f_sender", field: "sender" } },
      ],
    },
  ],
};

export const settingsRecord: Record<string, unknown> = {
  id: "settings-1",
  name: "TEST-SETTINGS",
  mode: "auto",
  sender: "ops@example.com",
  version: 3,
};
