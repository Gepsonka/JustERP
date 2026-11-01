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
key set, and rejects anything outside the module's namespace.

## Keys

- UI strings: `<module>.<area>.<name>` — for example
  `crm.lead.convert_action`.
- Metadata labels: the metadata path — for example
  `crm.Customer.fields.customer_name.label`, option values as
  `crm.Customer.fields.kind.options.Company`. The compiled source text
  stays the default; catalogs only override.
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
each remaining module's translation lands as its own ticket once the
kernel catalogs it builds on are stable.
