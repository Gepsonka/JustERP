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
| `doc_update`          | Changes fields of a document.                                                                                                                                                             |
| `doc_submit`          | Submits a draft, which makes it final. Refused for types with an approval workflow.                                                                                                       |
| `doc_cancel`          | Cancels a submitted document. Refused for types with an approval workflow.                                                                                                                |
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

The agent has the rights of its user, so the user you choose is the first
limit and the client's confirmation is the second.

**You cannot yet give one user a role of your own making.** You can create a
custom role, but it has no rights, and the permission matrix cannot give it
any: it only takes rights away from the roles that come with the modules.
In particular, no role that comes with JustERP can create sales orders
without also being able to submit them. If you want an agent to prepare
orders that a person submits, one of these has to stop it:

- **Confirmation in the client.** Allow the reading tools, and let the client
  ask you before `doc_create`, `doc_update`, `doc_submit`, `doc_cancel` and
  `doc_workflow_action`. They are separate tools so that you can treat them
  differently. This only helps if the agent has no other way to use the
  token: an assistant that can also run commands or read your files can read
  the token file and call the API without these tools. It can also read the
  session file and fetch new tokens with it, so the token's expiry does not
  stop it.
- **The permission matrix, for everyone with the role.** In
  [Access control](../administration/permissions.md#managing-access-admin-ui)
  a Tenant Admin can take the submit right on a record type away from a role
  such as Sales User. The API then refuses the submit, but for **every
  member with that role**. Only a document that someone shares with the user
  including the submit right is still an exception. A user with
  several roles keeps a right if any of the roles gives it. Workflow actions
  do not need the submit or cancel right: they depend on the write right and
  the roles named in the workflow.

What you can limit for the agent's user alone:

- **Its roles.** [Invite a separate user](../administration/users-and-invitations.md)
  for the agent and give it the shipped role with the fewest rights that
  does the job. A Stock User, for example, can read sales orders but not
  create or change them (it can create and submit delivery notes and stock
  entries). The history then also shows which changes were the agent's.
- **Whole modules.** A module profile blocks all record types of the modules
  it lists.
- **Certain records, with gaps.** A User Permission limits the user to
  certain records, such as one customer. It hides the other customers and
  the documents that link to them, but **not yet the table rows of those
  documents**: the user can still read the lines of a hidden order, with
  item, quantity and price
  ([#415](https://github.com/Gepsonka/JustERP/issues/415)). It also does not
  restrict types without such a link, such as items.

These are described in [Permissions](../administration/permissions.md).

Do not rely on instructions alone. Documents contain text written by
customers, suppliers and colleagues, and such text can try to give the agent
orders. The tools tell the agent to treat it as data, but only missing
rights are certain to stop it.

To stop an agent at once, deactivate its user: its token stops working
immediately.

## An agent that works unattended

There are no credentials made for machines yet: service accounts
([#412](https://github.com/Gepsonka/JustERP/issues/412)) and
[personal API keys](../not-available-yet.md#api) are planned. Until then an
unattended agent works as a separate user, and a scheduled job on your side
renews the token file as shown above, for example every 45 minutes. When the
sign-in session ends, someone has to sign in again.

Nobody confirms the calls of an unattended agent, so only the rights of its
user limit it: assume that it can do everything they allow, including
submitting.
