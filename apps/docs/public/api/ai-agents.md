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

## Get an access token

The server reads an access token from a file.

### As a service account

An administrator [creates the account](../administration/service-accounts.md)
with the scopes the agent needs. This fetches a token and keeps it fresh. A token
is valid for 15 minutes; run the script beside the agent, as a user of the
computer that the agent can't act as. It needs `bash`, `curl` and `jq`:

```bash
#!/usr/bin/env bash
# CLIENT_ID and CLIENT_SECRET come from the environment.
set -euo pipefail
umask 077
ERP=https://erp.example.com
FILE=~/.justerp/token
mkdir -p "$(dirname "$FILE")"
while true; do
  if jq -n '{client_id: env.CLIENT_ID, client_secret: env.CLIENT_SECRET}' |
    curl -sSf -H "Content-Type: application/json" -d @- "$ERP/auth/service-account/token" |
    jq -er .access_token > "$FILE.new" && mv "$FILE.new" "$FILE"; then
    sleep 600
  else
    echo "could not renew the token, trying again in 30 seconds" >&2
    sleep 30
  fi
done
```

The MCP server reads the file again for every call and needs no restart. The
agent only ever needs the token, so keep the secret where the agent can't read
it.

### As a user

A user's token is valid for one hour. This signs in and writes a token to a file only you can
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

## Configure the client

Add the server to your MCP client. For clients that use an `mcpServers`
file, with a checkout of JustERP and [uv](https://docs.astral.sh/uv/)
installed:

```json
{
  "mcpServers": {
    "justerp": {
      "command": "uv",
      "args": ["run", "--project", "/path/to/JustERP/apps/mcp", "erp-mcp"],
      "env": {
        "ERP_API_URL": "https://erp.example.com",
        "ERP_API_TOKEN_FILE": "/home/you/.justerp/token"
      }
    }
  }
}
```

| Variable                  | Meaning                                                                                                         |
| ------------------------- | --------------------------------------------------------------------------------------------------------------- |
| `ERP_API_URL`             | Address of JustERP, required. Must be `https`, except for your own machine. Redirects are not followed.         |
| `ERP_API_TOKEN_FILE`      | File holding the access token.                                                                                  |
| `ERP_API_TOKEN`           | The access token itself, instead of a file. Set only one of the two; changing it needs a restart of the server. |
| `ERP_API_TIMEOUT_SECONDS` | How long to wait for an answer, 30 by default.                                                                  |
| `ERP_API_ALLOW_HTTP`      | `true` allows `http` to another machine, which sends the token unencrypted. Only for a network you trust.       |

For an address on your own machine, proxy variables such as `HTTP_PROXY` are
ignored. For any other address they are followed: with `https` the proxy
only passes the encrypted connection on, with `http` it can read the token.
`SSL_CERT_FILE` and `SSL_CERT_DIR` are treated the same way, so `https` on
your own machine needs a certificate from a public authority; use `http`
there otherwise.

Then tell the agent which tenant to work in. Every tool takes a `tenant_id`,
and one that is not the token's own tenant is refused before anything is
sent. `GET /api/v1/session/tenants` lists the ids of your tenants.

## What the agent can do

| Tool                  | What it does                                                                                                                                                                              |
| --------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `doc_describe`        | Lists the document types the user can read, or explains one: fields, rights and workflow.                                                                                                 |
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
of a document shows the changes under the user's name. If somebody changed a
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
differently. This only helps if the agent has no other way to use the token: an
assistant that can also run commands or read your files can read the token file
and call the API without these tools. If it works as your user, it can also read
the session file and fetch new tokens with it.

Do not rely on instructions alone. Documents contain text written by
customers, suppliers and colleagues, and such text can try to give the agent
orders. The tools tell the agent to treat it as data, but only missing
rights are certain to stop it.

To stop an agent at once, disable its service account or deactivate its user:
its token stops working immediately.

## An agent that works unattended

Use a [service account](#as-a-service-account). Nobody confirms the calls of an
unattended agent, so only its scopes limit it: assume that it will do everything
they allow. Leave out _submit_ if a person should look first.
