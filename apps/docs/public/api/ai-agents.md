---
title: "AI agents (MCP)"
sidebar_position: 6
---

# AI agents (MCP)

JustERP has an MCP server, `erp-mcp`, that lets an AI assistant find, read,
create, change and submit documents. It runs on your computer, is started
by the assistant's app, and calls the JustERP API as one user in one tenant.
The agent can do what that user can do and nothing more.

## Get an access token

The server needs an access token of the user the agent works as. Tokens are
valid for one hour. This signs in and writes a token to a file only you can
read (it needs `curl` and `jq`):

```bash
umask 077
mkdir -p ~/.justerp
ERP=https://erp.example.com
read -r -p "Email: " EMAIL
read -r -s -p "Password: " PASSWORD; echo
EMAIL="$EMAIL" PASSWORD="$PASSWORD" jq -n '{email: env.EMAIL, password: env.PASSWORD}' |
  curl -sSf -o /dev/null -c ~/.justerp/session -H "Origin: $ERP" \
    -H "Content-Type: application/json" -d @- "$ERP/auth/sign-in/email"
curl -sSf -b ~/.justerp/session "$ERP/auth/token" | jq -r .token > ~/.justerp/token
```

Repeat only the last line to renew the token while the session lasts. The
MCP server reads the file again for every call, so it needs no restart. The
session file is as sensitive as a password: delete both files when you no
longer need them, or sign out.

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
| `ERP_API_URL`             | Address of JustERP, required. Use `https` for anything but your own machine. Redirects are not followed.        |
| `ERP_API_TOKEN_FILE`      | File holding the access token.                                                                                  |
| `ERP_API_TOKEN`           | The access token itself, instead of a file. Set only one of the two; changing it needs a restart of the server. |
| `ERP_API_TIMEOUT_SECONDS` | How long to wait for an answer, 30 by default.                                                                  |

Then tell the agent which tenant to work in. Every tool takes a `tenant_id`,
and one that is not the token's own tenant is refused before anything is
sent. `GET /api/v1/session/tenants` lists the ids of your tenants.

## What the agent can do

| Tool                  | What it does                                                                              |
| --------------------- | ----------------------------------------------------------------------------------------- |
| `doc_describe`        | Lists the document types the user can read, or explains one: fields, rights and workflow. |
| `doc_list`            | Finds documents by text or by filter, up to 50 at a time.                                 |
| `doc_get`             | Reads one document.                                                                       |
| `doc_create`          | Creates a draft. A repeated call with the same key returns the first draft.               |
| `doc_update`          | Changes fields of a document.                                                             |
| `doc_submit`          | Submits a draft, which makes it final.                                                    |
| `doc_cancel`          | Cancels a submitted document.                                                             |
| `doc_workflow_action` | Runs a workflow action such as an approval.                                               |

The server also has a few read-only tools for developers, which describe the
modules in a JustERP checkout.

Everything goes through the same checks as in the web app, and the history
of a document shows the changes under the user's name. If somebody changed a
document in the meantime, the agent's change is refused and it has to read
the document again.

The agent cannot delete or amend documents, attach files, comment (except
with a workflow action), change settings, or manage users.

## Limit the agent

- **Use a separate user with its own role.** [Invite a
  user](../administration/users-and-invitations.md) for the agent and give
  it only the rights it needs. An agent that prepares sales orders for
  review needs to read customers and items and to read and create sales
  orders, but not to submit them. See
  [Permissions](../administration/permissions.md). A separate user also
  makes the agent's changes recognisable in the history.
- **Keep confirmation on.** The tools tell the client which of them only
  read and which change documents. Most clients can allow reading and ask
  you before each change. Submitting, cancelling and workflow actions are
  separate tools so that you can treat them separately.
- **Do not rely on instructions alone.** Documents contain text written by
  customers, suppliers and colleagues, and such text can try to give the
  agent orders. The tools tell the agent to treat it as data, but only
  permissions and your confirmation are certain to stop it.

To stop an agent at once, deactivate its user: its token stops working
immediately.

## An agent that works unattended

There are no credentials made for machines yet: service accounts and
[personal API keys](../not-available-yet.md#api) are planned. Until then an
unattended agent works as a separate user, and a scheduled job on your side
renews the token file as shown above, at least once an hour. When the
sign-in session ends, someone has to sign in again.
