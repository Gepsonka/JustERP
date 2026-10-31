---
title: Managing modules
sidebar_position: 3
---

Enabling modules is per tenant: turning CRM on for one tenant never affects
any other tenant. Installing and upgrading module code, by contrast, is
platform-wide and done by the platform owner (see
[Upgrading](../deployment/upgrading.md)).

There is no in-app Apps catalog in this build — enabling and disabling are
CLI operations the platform owner runs for you. Ask them to run one of
these:

```bash
erp tenant enable demo crm    # dependencies come along automatically
erp tenant disable demo crm  # data is kept; re-enabling restores access
```

To see the current state:

```bash
erp tenant list               # every tenant: slug, name, status
erp tenant show demo          # one tenant's modules, users, and roles
erp modules list              # available modules, versions, enabled tenants
```

Disabling a module hides it from navigation, the API, and sample data, but
keeps its data — nothing is deleted, and re-enabling brings it back.
