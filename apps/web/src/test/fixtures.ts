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
  caller_rights: {
    create: true,
    write: true,
    delete: true,
    submit: true,
    cancel: true,
    export: true,
  },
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

export const customerKanbanView: CompiledView = {
  key: "test.Customer.kanban",
  view_type: "kanban",
  layout: [
    {
      kanban: {
        id: "kb_customers",
        group_by: "status",
        title_field: "customer_name",
        card_fields: ["email"],
        badge_fields: ["status"],
        column_order: ["Lead", "Active", "Inactive"],
        show_empty: true,
        card_limit: 20,
      },
    },
  ],
};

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
 * Neutral event fixtures for the calendar view (issue #56): `test.Task`
 * stands in for any date-bearing document type, since CRM ships no date
 * field. Used by unit, component and e2e tests — never `crm.*`.
 */
export const taskMeta: EntityMeta = {
  key: "test.Task",
  module: "test",
  table: "test.task",
  label: "Task",
  title_field: "title",
  search_fields: ["title"],
  metadata_version: 1,
  fields: [
    { name: "title", type: "data", label: "Title", required: true, in_list_view: true },
    { name: "due_date", type: "date", label: "Due date", in_list_view: true },
    {
      name: "priority",
      type: "select",
      label: "Priority",
      options: { choices: ["Low", "High"] },
    },
  ],
  views: {},
};

export const taskCalendarView: CompiledView = {
  key: "test.Task.calendar",
  view_type: "calendar",
  layout: [
    {
      calendar: {
        id: "cal_tasks",
        date_field: "due_date",
        title_field: "title",
        color_by: "priority",
      },
    },
  ],
};

export const taskRecords: Record<string, unknown>[] = [
  {
    id: "task-1",
    name: "TASK-00001",
    title: "Write report",
    due_date: "2026-05-01",
    priority: "High",
    version: 1,
  },
  {
    id: "task-2",
    name: "TASK-00002",
    title: "Review draft",
    due_date: "2026-05-15",
    priority: "Low",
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

/** Customers under an approval workflow, with a board by its states. */
export const approvalMeta: EntityMeta = {
  ...customerMeta,
  workflow: {
    workflow: "Approval",
    entity: "test.Customer",
    state_field: "workflow_state",
    initial_state: "Draft",
    states: [
      { name: "Draft", docstatus: 0 },
      { name: "Approved", docstatus: 1 },
      { name: "On Hold", docstatus: 1 },
    ],
    transitions: [],
  },
};

export const approvalKanbanView: CompiledView = {
  ...customerKanbanView,
  layout: [
    {
      kanban: {
        id: "kb",
        group_by: "workflow_state",
        title_field: "customer_name",
        column_order: ["Approved", "Draft"],
      },
    },
  ],
};

export const approvalRecords: Record<string, unknown>[] = customerRecords.map((record, index) => ({
  ...record,
  workflow_state: index === 0 ? "Approved" : "Draft",
}));
