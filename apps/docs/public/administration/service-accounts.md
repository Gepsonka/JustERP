---
title: Service accounts
---

A **service account** is an identity for a program: a web shop that sends
orders, a script that reads stock, an AI agent. It has no role and no password,
and nobody can sign in to the web app with it. It may do what its **scopes**
say, and the history of a document shows its name.

You find them under **Access control → Service accounts**. Only tenant admins
see the page. How a program signs in is described in
[Connect a program](../api/service-accounts.md).

## Create an account

1. Choose **New account** and give it a name that says which program uses it. Use
   one account per program, so that you can stop one without the others.
2. Add the record types it works with, and tick what it may do. Without scopes
   an account can sign in and do nothing. The list is grouped by module and has
   only the types that you may use yourself.
3. Save, then choose **Issue a secret**. Copy the client ID and the secret into
   the program's own settings. The secret is shown only this once; JustERP keeps
   only a hash of it.

| Action                  | What it allows                                                       |
| ----------------------- | -------------------------------------------------------------------- |
| Read                    | Open and list documents, with their rows and files. Always included. |
| Create                  | Make new documents. Types that can be submitted start as a draft.    |
| Change                  | Change documents, including those of others                          |
| Delete                  | Delete documents                                                     |
| Submit, Cancel          | Make a document final, or cancel it. Creating never includes this.   |
| Amend                   | Make a corrected copy of a cancelled document. Needs Create.         |
| Report                  | Totals and groups over the record type                               |
| Export                  | Download the records as a file                                       |
| Fields of level 1, 2, … | Fields that are kept from most people, such as cost prices           |

A document also needs **Read** on the records it links to. An account that
creates sales orders needs Read on customers and on items.

Comments belong to their document: an account with Read can see them, and one
that may also create or change such documents can write them. Reading alone is not
enough, because a comment notifies the people it mentions.

Settings, users, roles, webhooks, saved reports and templates are not in the
list: an account can't have them.

### Limit it to certain records

Under **Limits** you can pick records, for example one customer. The account then
sees only this customer and the documents that link to it, and a new document that
names another customer is refused. If a document leaves the field empty, it is
filled with a permitted record.

A limit narrows only the record types that have a link to the limited type. The
others **stay open**: an account limited to one customer still works with every
item. The window lists which of the chosen record types a limit does not narrow. If
the account has a type that you have no rights to, the window can't check that one
and says so; ask somebody who has them.
Rows count when an account writes, not when it reads: limited to one item, it sees
every order, but can't save one with a row for another item.
Look at this list when you limit an account to a company: orders and invoices have
no link to a company, so such a limit does not narrow them.

## Who answers for an account

You can only give an account what you may do yourself. From then on you answer
for it, and so does whoever issues its secret. The account can never do more
than these people **at that moment**:

- If you lose a right, the account loses it with its next request.
- If you hold a right only for your own records, "own" means the records that the
  account made. For now this counts for reading and for files. Whoever can read a
  record and holds such a right can still change, submit or delete it, and that
  goes for the account too. A limit, for example to one customer, narrows it.
- If you leave or are deactivated, the account can do nothing.
- Your own User Permissions and blocked modules count for it as well.

The page names who answers for each account, and warns if an account or a secret
can't do what the scopes say.

### Take an account over

When somebody leaves, another administrator takes over their accounts. You need to
hold the rights that the scopes give:

1. Choose **Take over** in the warning. From then on you answer for the account.
   Its scopes and limits stay as they are.
2. Open the secrets. A secret issued by somebody who left does nothing any more:
   issue a new one and put it into the program.
3. Revoke the old secret. The warning is gone.

Changing the scopes or limits yourself also makes you answer for the account.
Saving a new name alone doesn't.

## Change a secret

An account can have two secrets at a time, so that you can change one without
stopping the program:

1. Choose how long the current secret still works: not at all, one day or seven
   days. A secret that ends sooner by itself is not made longer.
2. Issue a new secret and put it into the program.
3. Look at **Last sign-in** of the new secret to see that the program uses it.
   Then revoke the old one, or let it end by itself.

If a secret may have leaked, **revoke** it at once.

## Stop an account

Revoking a secret, disabling or deleting the account and changing its scopes all
work from the program's next request on. It doesn't matter that it is signed in.
One thing ends later: a link to download a file, which the program asked for just
before, works for **up to 15 minutes** after it was made. The link leads straight
to the file storage and is not checked again.

A deleted account can't be brought back; the history keeps its name.

## What an account can never do

- Take a workflow step. A step names the roles that may take it, and an account
  has none. Where a workflow is active, it can't submit outside it either.
- Read a document only because somebody shared it, or share one itself.
- Manage accounts, users, roles, settings or modules.
- Import files, print, open saved reports and dashboards, or order a report as a
  file. It can export lists with the **Export** action.

Every change to an account is in the [audit log](naming-and-audit.md#history-and-audit)
with the person who made it: creating it, its scopes and limits, and issuing and
revoking secrets. The secret itself is never written there.

## From the command line

On your own server you can create an account and its first secret without the web
app. The member named with `--granted-by` answers for it, with the same rules:

```bash
erp service-account create demo "Web shop" --granted-by admin@example.com \
  --scope sales.SalesOrder=create \
  --scope crm.Customer=read \
  --scope inventory.Item=read
```

`erp service-account issue-secret demo "Web shop" --granted-by admin@example.com`
issues another secret; `--overlap-hours` says how long the one before still
works (24 by default). Limits are set in the web app or through the API.
