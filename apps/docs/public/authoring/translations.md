---
title: "Translating your module"
sidebar_position: 6
---

A module ships its own catalogs in its own namespace, loaded only when
the module is installed. Kernel strings stay kernel: a module catalog
can never override them.

## Layout

Catalogs live in the module directory as package data:

```
modules/crm/src/erp_crm/i18n/en.json   # source, always required
modules/crm/src/erp_crm/i18n/de.json
modules/crm/src/erp_crm/i18n/ja.json
```

Declare the complete languages (beyond English) in `module.yaml`:

```yaml
i18n:
  languages: [de, ja]
```

`erp i18n check` requires exactly those files with exactly the English
key set, and rejects anything outside the module's namespace. A catalog
marked `_meta.completeness: partial` may omit keys while it falls back to
English. It also checks metadata labels: every entity title, field label,
help text (`options.help`), select choice, explicit view-node label, workflow
state and workflow step in `metadata/` needs an English
catalog key (and a translation in every complete language), and so does every
role that `permissions.yaml` or a workflow names. Navigation is
covered too: every `section:` a module declares and the title used by
automatic entity rows needs `<module>.nav.section.<slug>` in English and
in each declared language. A module without a catalog (such as
`notifications`) uses the shared `nav.section.<slug>` kernel
key instead, and kernel menu entries use shared keys too. Where record types are
grouped by module, the heading is the menu section with the module's title; add
`<module>.title` if the module has no section of that name. Add the keys when
you add the field or menu, not after the first missing label report.

## Keys

- UI strings: `<module>.<area>.<name>` — for example
  `crm.lead.convert_action`.
- Metadata labels: the metadata path — for example
  `crm.Customer.fields.customer_name.label`, option values as
  `crm.Customer.fields.kind.options.Company`, and the help text below a
  field as `crm.Customer.fields.kind.help`. The compiled source text
  stays the default; catalogs only override.
- Workflow states and steps:
  `purchasing.PurchaseOrder.workflow.states.Pending Approval` and
  `purchasing.PurchaseOrder.workflow.actions.Approve`. Documents, conditions
  and the API keep using the name itself; only what people see changes.
- Roles: `<module>.roles.<role name>`, for example `crm.roles.Sales User`, in
  every module that names the role, because any of them may be installed
  alone. The kernel has the texts of its own roles, such as Tenant Admin. In a
  frontend, `useI18n().roleLabel(name)` gives the text. States and roles that a
  company adds itself stay as typed.
- User-facing errors: `<module>.error.<code>`, for example
  `tax_hu.error.unknown_category`; raise
  `ValidationError(..., code="tax_hu.error.unknown_category")` (and put
  the same code on the field error) so the API can localize the detail
  and the field message while logs keep the English text.
- The message for a duplicate in one of your unique indexes, when the general
  "already exists" does not say enough: `<module>.conflict.<index name>`.
- Every key must start with `<module>.`. Anything else is ignored at
  load time and fails the check.

## Frontend

```tsx
import { useI18n } from "@justerp/engine";

const { t } = useI18n();
t("crm.lead.convert_action");
t("crm.lead.converted", { name: opportunity.name });
```

Register the catalogs once in the module entry point so they load only
with the module:

```tsx
import { defineFrontendModule, registerModuleCatalogs } from "@justerp/engine";

registerModuleCatalogs("crm", import.meta.glob("../../src/erp_crm/i18n/*.json"));

export default defineFrontendModule({ name: "crm" /* … */ });
```

A select stores its value and shows its label. The metadata API returns a
choice as `{ value: "Company", label: "Unternehmen" }` when the user's language
calls it something else, and as the plain string `"Company"` otherwise, so read
both forms. Show a stored value with `choiceLabel` and always save and filter
with the value:

```tsx
import { choiceLabel } from "@justerp/engine";

<Badge>{choiceLabel(field, record.kind)}</Badge>;
```

A module's catalogs load after the app has started. Until they are in,
the module's pages show the loading state and its slot contributions are
not there yet, so nobody sees a key. After five seconds they show up all
the same. If neither the language's file nor the English one has arrived by
then, the keys show until the texts come, so that every control still has a
name. You need no code for this: routes and slots are covered, and `t()`
handles the rest. Call
`t()` while rendering, not once in an initial state, so that a late text
is filled in.

Messages resolve per key (requested → base → English); missing keys
render the key itself in development with a console warning, never a
crash. Tenant string overrides layer over module catalogs the same way
as over kernel ones.

## Backend

```python
from erp_core.i18n import module_translate

module_translate("crm", "crm.lead.convert_action", language="de")
```

`load_module_catalog` returns `None` for uninstalled modules: absent
modules have absent catalogs, enforced by a test per module.

## Growing language by language

Translating the next language is one catalog plus one `module.yaml`
entry — no code change. `erp i18n stats` shows per-language coverage;
the Phase 3 finance modules ship English plus Hungarian (beta,
machine-assisted draft) in this release, and each remaining module's
translation lands as its own ticket once the kernel catalogs it builds on
are stable.
