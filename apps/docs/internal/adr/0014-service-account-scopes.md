# ADR-0014: service accounts are authorised by scopes

- Date: 2026-12-26
- Status: accepted
- Deciders: maintainer (scopes, not roles), implementation of issue #412
- Supersedes: none
- Superseded by: none

## Context

Unattended programs (agents, integrations, remote modules) need an identity of
their own. The table `core.service_account` existed, but nothing created an
account, the sign-in service had no sign-in for one, and the API authorised
documents by role while a service token carried only scopes that no check read.

The maintainer decided on 26 December 2026 that service accounts use scopes,
never roles. A scope can say what no role can say today: create sales orders,
but do not submit them.

## Decision

### 1. What a scope looks like

A scope names one **record type** and the **actions** allowed on it:

```json
{ "entity": "sales.SalesOrder", "actions": ["read", "create"], "field_levels": [] }
```

- Actions: `read`, `create`, `write`, `delete`, `submit`, `cancel`, `amend`,
  `report`, `export`. The other rights people have (`share`, `print`,
  `email`, `set_user_permissions`) can't be given to an account yet, and imports
  are closed to them. `report` is an action of scopes only: people build reports
  with their right to read.
- Every scope includes `read`: the API answers each write with the document.
- `amend` makes a new document out of a cancelled one, so it needs `create` in
  the same scope.
- `create` covers the fields that the new document is filled with. Changing a
  stored document needs `write`.
- `field_levels` opens fields above level 0. Level 0 is always included, higher
  levels never are unless they are named.
- Rows of a child table follow the scope of their document. A child type can't
  be named in a scope.
- Settings pages can't be named, and neither can record types marked
  `people_only: true` in their definition: records that configure the system or
  run with other rights than the caller's (webhook subscriptions, saved reports
  and dashboards, print formats, label and mail templates, exchange rate
  settings, and the company, which says who issues the invoices), what belongs to one person (saved list settings), and comments, which
  an account reads and writes through their document. Without the
  mark, `write` on webhook subscriptions would send every document elsewhere.
- There are no wildcards. `sales.*` would grow with every module upgrade
  without anybody having decided it.

As text (command line, `GET /api/v1/me`) a scope reads `sales.SalesOrder:create`.

**Limits to certain records** belong to the account, not to one scope:

```json
{ "entity": "crm.Customer", "values": ["<document id>"] }
```

A limit works like a User Permission: every record type with a link to a
customer shows only the documents of that customer, the customer list shows
only that customer, and a new document that names another one is refused. It
uses the filter that User Permissions and record rules already go through, so
lists, links, totals, files and exports follow without code of their own.

**A limit narrows only types with a link to the limited one.** The others stay
open, and that can be most of them: orders and invoices have no link to a company,
so a limit to one company leaves them all visible. The dialog therefore lists the
chosen record types that a limit does not narrow, and the API says for each type
which types it links to. Refusing such scopes instead would make limits useless:
an order integration for one customer needs every item.

A limit on a record that the administrator can't see may stay or go, but not be
added. Keeping it gives nobody more: the account never does more than they may do.

Scopes and limits are two JSON columns of `core.service_account`. One change is
one audit row with the old and the new value, and a request needs one read.

### 2. Where the access decision lives

`erp_core.permissions.PermissionStore` answers what a caller may do with a
record type. Every path already asks it: lists, rows, links, totals, files,
history, comments, workflow steps, exports, reports and module code.

- For a person it returns the grants of the roles, as before.
- For an account it returns the grants that follow from the scopes, and only
  those. No role grant is in the answer, so code that forgets about accounts
  finds nothing and refuses.

An account has no roles. `ctx.roles` is empty, so a check for a role name
refuses it. `RequestContext.account` carries the scopes, read from the database
on every request.

**Routes are closed to accounts by default.** `get_request_context` refuses a
service token on every route whose endpoint is not marked with
`@allow_service_accounts`. A new route can't forget the question: without the
mark the answer is no. The open routes are listed in a test, so opening one is a
visible change.

### 3. Nobody grants more than they may do

An account acts **for the people who answer for it**: whoever last set its
scopes and limits (`granted_by`), and whoever issued the secret it signed in
with (`core.service_account_secret.created_by`). On every request the account
may do what its scopes say **and** what each of these people may do at that
moment: their role grants, field levels, record rules, User Permissions and
blocked modules.

- _When it is given:_ the API refuses a scope that the caller doesn't hold.
  This covers all scopes and limits of the account, not only the changed ones.
- _What counts as holding it:_ roles have no separate say about every action.
  Whoever may create may amend, as in the web app. `report` needs `read`, as it
  does for people. `create` needs `write` as well (for owned documents is
  enough), because a new document is filled in under that right. `export` needs
  the export right of a role.
- _When a secret is issued or an account is enabled:_ refused as well unless the
  caller holds everything the account may do. Otherwise a new secret would be a
  way to more rights.
- _When the person's rights shrink later:_ the account loses the same rights
  with the next request. When the person leaves the tenant or is deactivated,
  the account can do nothing. Another administrator takes it over: they save the
  scopes again (`PATCH` with the `scopes` as they are, "Take over" on the screen),
  issue a new secret and revoke the old one. The screen names the person, says
  whether they left, and shows what is not in effect, separately for the account
  (`granted_by`) and for each secret (whoever issued it).
- _Creating is decided at level 0._ Whoever may write fields of a higher level
  fills them in on a new document, but may not make or amend one for that reason.

"Own documents" means the account's own: a grant for owned documents only, and
`$user.id` in a record rule, refer to the account. Record rules for a role apply
when a person who answers for the account has that role. Changing, submitting and
deleting a document ignore "owned only" today, for people and so for accounts
(#433). An account gets no more than its person this way, but no less either.

Revoking a secret, disabling and deleting need no such check, since they only
take away.

### 4. Tokens and secrets

- An account can have two live secrets. A new one is shown once. The one before
  it keeps working for an overlap chosen by the administrator (24 hours unless
  they say otherwise, at most 30 days). Every time is the database's, never that of
  an API server. Without an overlap the earlier secret is revoked, not timed.
- A secret is 256 random bits, so a plain SHA-256 is stored: there is nothing to
  guess that a slow hash would protect. `core.service_account_secret` keeps the
  hash, the last four characters, who issued it and when it ends. The audit
  trail leaves the hash out.
- `POST /auth/service-account/token` on the sign-in service takes `client_id`
  (the account) and `client_secret`, and answers with an access token of
  **15 minutes**. The sign-in service hashes the secret and asks the engine
  (`POST /internal/v1/service-account-claims`), so the secret itself never
  reaches the engine. Every failure gives the same `401 invalid_client`. The
  endpoint has a rate limit (`AUTH_SERVICE_TOKEN_RATE_LIMIT`, 30 a minute). Tokens
  count per account, so a busy program doesn't slow down the others behind the
  same address. Refused requests count per client address, since nobody knows
  whose they are: a program with a wrong secret can still use up the attempts of
  its neighbours. A request that fails because the engine is away counts for
  nobody.
- The token carries `tenant_id`, `principal_type: "service"` and `secret_id`. It
  carries no scopes: they would be out of date after a change.
- **Everything works at once.** For every request the API reads the account and
  the secret named in the token. A disabled or deleted account, a revoked or
  ended secret and changed scopes count from the next request on. The 15 minutes
  only limit how long a leaked token is of use to somebody who can't renew it.
- An account keeps an identity user without a password, whose id is the `sub` of
  the token and the author of its changes. The engine refuses claims for it on
  the way people sign in, so it can't get a web session token.
- Deleting an account keeps its row (`deleted_at`), so the history still shows
  its name. Its scopes are emptied, its secrets revoked, and the identity user and
  the answers stored for repeated requests are removed.

### 5. What happens where

| Path                                                                                                        | Answer for an account                                                                                                                                                                                                                                                    |
| ----------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Lists, documents, links, totals, history                                                                    | by scope and limits                                                                                                                                                                                                                                                      |
| Submit, cancel, amend, delete                                                                               | by their own action; `create` or `write` never includes them                                                                                                                                                                                                             |
| Workflow steps                                                                                              | refused: a step names the roles that may take it, and an account has none. While a workflow is active, submitting outside it is refused as for everybody                                                                                                                 |
| Editing in a workflow state with roles                                                                      | refused for the same reason                                                                                                                                                                                                                                              |
| Field levels                                                                                                | level 0, plus the levels named in the scope                                                                                                                                                                                                                              |
| Record rules                                                                                                | applied, see section 3                                                                                                                                                                                                                                                   |
| Shares                                                                                                      | never count for an account, not even a share with everybody; an account can't share                                                                                                                                                                                      |
| Files                                                                                                       | follow their document                                                                                                                                                                                                                                                    |
| Comments                                                                                                    | reading needs `read` on the document; writing needs `create` or `write` as well, since a comment notifies people                                                                                                                                                         |
| Exports                                                                                                     | need `export` (and `read`) on the record type, by the same check as for people; an account sees its own exports only, and the file goes with the scope                                                                                                                   |
| Reports                                                                                                     | a report built on one record type needs `report`; saved reports and query reports are refused, since their access is a list of roles. Report files are refused too: the worker writes them with the roles its requester has at that moment, and does not load an account |
| Metadata                                                                                                    | the description of a record type needs `read` on it, with the fields the account may see; the menu lists the types it can read                                                                                                                                           |
| Settings pages, users, roles, sharing, customising, modules, platform, imports, notifications, live updates | closed                                                                                                                                                                                                                                                                   |
| Module routes                                                                                               | closed until the module marks a route                                                                                                                                                                                                                                    |
| MCP                                                                                                         | the MCP server calls the same API with the same token, so nothing is different                                                                                                                                                                                           |

## Alternatives considered

- **Roles for accounts,** also as one hidden role per account: ruled out by the
  maintainer. Module grants belong to shipped roles and a tenant can only
  tighten them, so a role can't express "create but not submit".
- **Scopes in the token only.** A change would work after the token ends. With
  them in both places the two would differ for up to 15 minutes.
- **Checking grants only when they are given,** and leaving the account alone
  afterwards. A person could keep their rights through an account after losing
  them. The price of the decision is that an account stops when its person
  leaves. That is visible in the screen and one administrator can repair it.
- **Cutting the stored scopes when somebody's rights change.** Rights change in
  many places (roles, profiles, the permission matrix, module upgrades), and one
  forgotten place would be a hole. It would also not come back when the right
  does.
- **A filter per scope** for limits, like a record rule. One type without the
  filter would show the documents of every customer, and a filter doesn't check
  what a new document names.
- **Secrets in the sign-in service's database.** The API would have to ask that
  service on every request to notice a revoked secret, or accept a delay.
- **A list of routes closed to accounts.** A new route would be open until
  somebody remembers the list.

## Consequences

- An integration depends on the people behind it. Administrators are told so
  when they create an account.
- To link a customer or an item, an account needs `read` on those types, as a
  person does. A typical order integration has a handful of scopes.
- A new record type that configures the system needs `people_only: true`. Where
  only administrators may write, loading the metadata asks for a choice: without
  `people_only` set to `true` or `false` it is an error. A type that other roles
  write as well (label templates, reports) still depends on the module guide and
  on review.
- Opening a route to accounts is one line plus an entry in the test. Its handler
  must take its rights from the engine and not from role names.
- The rights that accounts can't have yet (`print`, `email`), imports and the
  closed module routes can be opened one by one.
- Quotas per account and OAuth for third parties are not part of this decision.
