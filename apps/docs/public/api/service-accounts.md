---
title: "Connect a program"
sidebar_position: 5
---

# Connect a program

A program signs in with a **service account**: a client ID and a secret that an
administrator [creates in Access control](../administration/service-accounts.md).
It exchanges them for an access token and calls the API with it. The
[MCP server for AI agents](ai-agents.md) does this by itself.

## Get a token

```bash
export ERP=https://erp.example.com
export CLIENT_ID=…       # from the administrator
export CLIENT_SECRET=…   # keep it out of your code and shell history

TOKEN=$(jq -n '{client_id: env.CLIENT_ID, client_secret: env.CLIENT_SECRET}' |
  curl -sSf -H "Content-Type: application/json" -d @- \
    "$ERP/auth/service-account/token" | jq -er .access_token)
```

The answer looks like this:

```json
{ "access_token": "eyJ…", "token_type": "Bearer", "expires_in": 900 }
```

A token works for 15 minutes. Get a new one shortly before it ends, or when the
API answers `401`. There is no refresh token: use the secret again. Keep the
token and reuse it, since the number of tokens per account and minute is limited.
Other accounts are not affected when one asks too often. Requests with a wrong
client ID or secret count per address instead: after too many of them, every
program behind that address has to wait a minute.

| Answer | Meaning                                                                                                                                           |
| ------ | ------------------------------------------------------------------------------------------------------------------------------------------------- |
| `401`  | The client ID or the secret is wrong, or the account is disabled or deleted, or the secret has ended. The answer is the same for all, on purpose. |
| `429`  | Too many tokens for this account, or too many refused requests from your address. Wait as long as the `X-Retry-After` header says, in seconds.    |
| `503`  | Sign-in is not available right now. Try again later.                                                                                              |

The token belongs to one tenant, the one the account was created in.

## Example: draft a sales order

This account has three scopes: create on `sales.SalesOrder`, and read on
`crm.Customer` and `inventory.Item`. It can prepare orders, and a person submits
them.

```bash
CUSTOMER=$(curl -sSf -G -H "Authorization: Bearer $TOKEN" \
  "$ERP/api/v1/resource/crm.Customer" --data-urlencode "limit=1" | jq -er '.items[0].id')
ITEM=$(curl -sSf -G -H "Authorization: Bearer $TOKEN" \
  "$ERP/api/v1/resource/inventory.Item" --data-urlencode "limit=1" | jq -er '.items[0].id')

ORDER=$(jq -n --arg customer "$CUSTOMER" --arg item "$ITEM" '{
    customer: $customer,
    order_date: "2026-03-02",
    currency_code: "EUR",
    lines: [{item: $item, qty: "2", rate: "42.50"}]
  }' |
  curl -sSf -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -H "Idempotency-Key: shop-order-1001" -d @- \
    "$ERP/api/v1/resource/sales.SalesOrder")
echo "$ORDER" | jq '{name, status, version}'
```

The `Idempotency-Key` makes a repeated call safe: it returns the first order and
doesn't make a second one. Use a key of your own system, such as the number of
the shop's order. If the account may no longer read that order, the repeated call
answers `403` or `404` and still makes no second one. After an anonymization it
answers `410` and names the order.

Submitting is refused, because no scope allows it:

```bash
echo "$ORDER" | jq '{version}' |
  curl -sS -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d @- \
    "$ERP/api/v1/resource/sales.SalesOrder/$(echo "$ORDER" | jq -r .id)/actions/submit"
```

```json
{
  "type": "forbidden",
  "title": "Forbidden",
  "status": 403,
  "detail": "You do not have submit access to sales.SalesOrder.",
  "details": { "entity": "sales.SalesOrder", "right": "submit" }
}
```

## What an account can call

- **Documents** under `/api/v1/resource/{entity}`: lists, reading, creating,
  changing, lifecycle actions, links, totals, history, comments and files, each
  if a scope allows it.
- **What it can use**: `GET /api/v1/meta/navigation` lists the record types it
  can read, and `GET /api/v1/meta/{entity}` describes one, with the fields and
  rights the account has.
- **Exports** of a record type, and **reports** built in the request
  (`POST /api/v1/m/reporting/run/builder`).
- `GET /api/v1/me`, which returns the id the history shows for the account's
  changes (`user_id`), the tenant and the scopes. Use it to test the connection.

Every other route answers `403` and says that it is not open to service
accounts. So does every workflow step, because a step belongs to a role.

A `403` on a document means that a scope is missing, or that somebody who
answers for the account may not do it any more. The administrator sees which one
in Access control. A document outside the account's limits is a `404`, as if it
didn't exist.

## Change the secret

The administrator issues a second secret, and both work until the first one
ends. Put the new secret into your program within that time. A revoked secret
also ends the tokens made with it: the next call answers `401`.
Links to files that you got before still work until they expire, 15 minutes after
they were made (`expires_in`).

If your program holds the secret, keep it in a secret store or in a file that
only the program's user can read. Secrets begin with `jerp_sa_`, so that
scanners can find one that was committed by mistake.
