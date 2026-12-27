---
title: "AI agents (MCP)"
sidebar_position: 6
---

# AI agents (MCP)

JustERP has an MCP server, `erp-mcp`, that lets an AI assistant find, read,
create, change and submit documents. It runs on your computer, is started
by the assistant's app, and calls the JustERP API in one tenant, as one user or
as one [service account](service-accounts.md). The agent can do what that user or
account can do and nothing more.

Use a service account if the agent works on its own, or if it should prepare
documents and not submit them. Use your own user if you sit beside it and confirm
what it does.

## Set it up with a service account

You need a checkout of JustERP and [uv](https://docs.astral.sh/uv/) on the
computer that the assistant runs on.

### 1. Create the account

An administrator [creates a service account](../administration/service-accounts.md)
under **Access control → Service accounts**. Use one account per agent, and give
it as few scopes as the job allows:

| The agent should                            | Scopes                                                                |
| ------------------------------------------- | --------------------------------------------------------------------- |
| Look up customers and items, change nothing | **Read** on customers (`crm.Customer`) and items (`inventory.Item`)   |
| Follow sales orders, change nothing         | **Read** on sales orders (`sales.SalesOrder`), customers and items    |
| Draft sales orders for a person to submit   | **Create** on sales orders, **Read** on customers and items           |
| Draft them and correct its own drafts       | Also **Change** on sales orders; this covers the drafts of others too |

A document needs **Read** on every type it links to. **Submit** and **Cancel**
are scopes of their own, and an agent that prepares documents needs neither.

Then choose **Issue a secret** and copy the client ID and the secret.

### 2. Store the secret

Put the secret into a file that only you can read. This asks for it, so that it
doesn't end up in your shell history. Run it in `bash`:

```bash
umask 077
mkdir -p ~/.justerp
read -r -s -p "Secret: " SECRET; echo
printf '%s' "$SECRET" > ~/.justerp/secret
unset SECRET
```

### 3. Configure the client

Add the server to your MCP client. For clients that use an `mcpServers` file:

```json
{
  "mcpServers": {
    "justerp": {
      "command": "uv",
      "args": ["run", "--project", "/path/to/JustERP/apps/mcp", "erp-mcp"],
      "env": {
        "ERP_API_URL": "https://erp.example.com",
        "ERP_API_CLIENT_ID": "0b7c2f6e-1c1d-4f5e-9a51-3f0f6c0a7d42",
        "ERP_API_CLIENT_SECRET_FILE": "/home/you/.justerp/secret"
      }
    }
  }
}
```

The server gets its access token itself and renews it before it ends. Nothing
else has to run beside it. In a container, point `ERP_API_CLIENT_SECRET_FILE` at
a mounted secret, such as `/run/secrets/justerp`.

### 4. Tell the agent where to work

Every tool takes a `tenant_id`. An account belongs to one tenant, and any other
is refused before anything is sent; the refusal names the account's own tenant.
Put that id into the agent's instructions. Then ask the agent which document
types it can read: it calls `doc_describe`, and you see that the connection works.

## When the account can't sign in

The tools answer in plain words, and the server stays up:

- **The account was disabled or deleted, or its secret was revoked, has ended or
  is wrong.** JustERP gives the same answer for all of these on purpose, so the
  message lists them. The server doesn't ask again for a minute, and calls in that
  time get the same message. Once the account is enabled again, the next call
  after that minute works.
- **You issued a new secret.** Replace the content of the file; the next call uses
  it at once. A secret in `ERP_API_CLIENT_SECRET` needs a restart of the server.
- **A scope is missing.** The message names it, for example
  `sales.SalesOrder:submit`. A scope the administrator adds counts for the next
  call.
- **JustERP can't be reached.** The server tries again after half a second and
  after one and a half, and then says so. A change that may have been saved is never sent again by itself.

Settings that contradict each other, such as a token and a secret, stop the server
when it starts, with a message that names them.

## Use your own user instead

The server then needs an access token of yours, which is valid for one hour and
which you renew. This signs in and writes a token to a file only you can
read. Run it in `bash` (on macOS, start `bash` first); it needs `curl` and
`jq`:

```bash
umask 077
mkdir -p ~/.justerp
ERP=https://erp.example.com
read -r -p "Email: " EMAIL
read -r -s -p "Password: " PASSWORD; echo
EMAIL="$EMAIL" PASSWORD="$PASSWORD" jq -n '{email: env.EMAIL, password: env.PASSWORD}' |
  curl -sSf -o /dev/null -c ~/.justerp/session -H "Origin: $ERP" \
    -H "Content-Type: application/json" -d @- "$ERP/auth/sign-in/email"
```

```bash
umask 077
ERP=https://erp.example.com
curl -sSf -b ~/.justerp/session "$ERP/auth/token" | jq -er .token > ~/.justerp/token.new &&
  test -s ~/.justerp/token.new &&
  mv ~/.justerp/token.new ~/.justerp/token
```

Repeat only the second part to renew the token while the session lasts. It
replaces the file in one step, so a failed renewal leaves the old token in
place. The MCP server reads the file again for every call and needs no
restart. The session file is as sensitive as a password: delete both files
when you no longer need them, or sign out.

The token belongs to the tenant that was active when it was issued. To work
in another tenant, [switch tenant](index.md#authentication) and fetch a new
token.

Configure the client as [above](#3-configure-the-client), with
`ERP_API_TOKEN_FILE` in place of the client ID and the secret.

## Settings

| Variable                     | Meaning                                                                                                                            |
| ---------------------------- | ---------------------------------------------------------------------------------------------------------------------------------- |
| `ERP_API_URL`                | Address of JustERP, required. Must be `https`, except for your own machine. Redirects are not followed.                            |
| `ERP_API_CLIENT_ID`          | The service account's client ID.                                                                                                   |
| `ERP_API_CLIENT_SECRET_FILE` | File holding the account's secret. It is read again for every call.                                                                |
| `ERP_API_CLIENT_SECRET`      | The secret itself, instead of a file. Other programs of the same user can often read a program's environment, so prefer the file.  |
| `ERP_API_TOKEN_FILE`         | File holding a finished access token, instead of an account. It is read again for every call.                                      |
| `ERP_API_TOKEN`              | The access token itself, instead of a file. Changing it needs a restart of the server.                                             |
| `ERP_AUTH_URL`               | Address of the sign-in service, if it isn't the one of `ERP_API_URL`, as in a development setup. The server adds `/auth/…` itself. |
| `ERP_API_TIMEOUT_SECONDS`    | How long to wait for an answer, 30 by default.                                                                                     |
| `ERP_API_ALLOW_HTTP`         | `true` allows `http` to another machine, which sends tokens and secrets unencrypted. Only for a network you trust.                 |

For an address on your own machine, proxy variables such as `HTTP_PROXY` are
ignored. For any other address they are followed: with `https` the proxy
only passes the encrypted connection on, with `http` it can read the token and the secret.
`SSL_CERT_FILE` and `SSL_CERT_DIR` are treated the same way, so `https` on
your own machine needs a certificate from a public authority; use `http`
there otherwise.

## What the agent can do

| Tool                  | What it does                                                                                                                                                                              |
| --------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `doc_describe`        | Lists the document types it can read, or explains one: fields, rights and workflow.                                                                                                       |
| `doc_list`            | Finds documents by text or by filter, up to 50 at a time.                                                                                                                                 |
| `doc_get`             | Reads one document.                                                                                                                                                                       |
| `doc_create`          | Creates a document. Types that can be submitted start as a draft; others, such as customers and prices, are in use at once. A repeated call with the same key returns the first document. |
| `doc_update`          | Changes fields of a document. `null` empties a field.                                                                                                                                     |
| `doc_submit`          | Submits a draft, which makes it final. Refused for types with an approval workflow.                                                                                                       |
| `doc_cancel`          | Cancels a submitted document. Refused if the approval workflow has its own step to cancel.                                                                                                |
| `doc_workflow_action` | Runs a workflow action such as an approval.                                                                                                                                               |

The server also has a few read-only tools for developers, which describe the
modules in a JustERP checkout.

Everything goes through the same checks as in the web app, and the history
of a document shows the changes under the name of the user or account. If somebody changed a
document in the meantime, the agent's change is refused and it has to read
the document again.

The tools cannot delete or amend documents or attach files. What else the
agent can reach depends on its user's role, because some settings and
comments are documents too. An agent working as a Tenant Admin can, for
example, change the company, webhook subscriptions and other people's
comments. Do not let an agent work as an administrator.

## Limit the agent

Give the agent only the rights it needs, and let the client ask you before the
steps that matter.

**With a service account** you choose each action. An account with _create_ on
sales orders and _read_ on customers and items prepares orders, and the API
refuses to submit them, whatever the agent tries. You can also limit it to
certain records, such as one customer. It can't take workflow steps at all. See
[Service accounts](../administration/service-accounts.md).

**With a user** you choose among roles, which are coarser: no role that comes
with JustERP can create sales orders without also being able to submit them, and
the permission matrix takes a right away from everybody with the role. For the
agent's user alone you can choose:

- **Its roles.** [Invite a separate user](../administration/users-and-invitations.md)
  and give it the shipped role with the fewest rights that does the job.
- **Whole modules.** A module profile blocks all record types of the modules
  it lists.
- **Certain records.** A User Permission limits the user to certain records and
  hides the documents that link to others. A document that someone shares with
  the user stays visible to it.

These are described in [Permissions](../administration/permissions.md). Do not
let an agent work as an administrator.

**Confirmation in the client.** Allow the reading tools, and let the client ask
you before `doc_create`, `doc_update`, `doc_submit`, `doc_cancel` and
`doc_workflow_action`. They are separate tools so that you can treat them
differently. This only helps if the agent has no other way in: an assistant that can
also run commands or read your files can read the secret or the token file and call
the API without these tools. With an account, its scopes still hold; with your user,
the session file even gives it new tokens.

Do not rely on instructions alone. Documents contain text written by
customers, suppliers and colleagues, and such text can try to give the agent
orders. The tools tell the agent to treat it as data, but only missing
rights are certain to stop it.

To stop an agent at once, disable its service account or deactivate its user:
its token stops working immediately.

## An agent that works unattended

Use a [service account](#set-it-up-with-a-service-account). Nobody confirms the calls of an
unattended agent, so only its scopes limit it: assume that it will do everything
they allow. Leave out _submit_ if a person should look first.
