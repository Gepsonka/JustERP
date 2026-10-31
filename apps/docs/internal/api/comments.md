---
title: "Comments and mentions"
---

# Comments and mentions (`ARCHITECTURE.md` §20)

Collaboration on any document, with no per-entity code. A comment targets a
document through `reference_entity` (the entity key, e.g. `crm.Customer`)
plus `reference_id` (the document id) — the same idea as a dynamic link.
Comments live in the `core.Comment` entity (`core.comment` table), so they
get tenant isolation, RLS, audit and the standard columns for free.

## Endpoints

| Method & path                                                 | Purpose            | Success | Notes                                                       |
| ------------------------------------------------------------- | ------------------ | ------- | ----------------------------------------------------------- |
| `GET /api/v1/resource/{entity}/{id}/comments?limit=&cursor=`  | List, newest first | `200`   | `limit` default 50, max 200; keyset over `(created_at, id)` |
| `POST /api/v1/resource/{entity}/{id}/comments`                | Comment            | `201`   | Author comes from the token, never the body                 |
| `PATCH /api/v1/resource/{entity}/{id}/comments/{comment_id}`  | Edit the body      | `200`   | Only the author; sets `edited_at`                           |
| `DELETE /api/v1/resource/{entity}/{id}/comments/{comment_id}` | Delete             | `204`   | Soft delete; author or Tenant Admin                         |

List items look like:

```json
{
  "items": [
    {
      "id": "…",
      "author": { "id": "…", "label": "Ada Admin" },
      "at": "2026-10-31T00:00:00+00:00",
      "edited": false,
      "edited_at": null,
      "body": "please review",
      "mentions": ["…"]
    }
  ],
  "next_cursor": "ey…"
}
```

## Authorisation

Every route first resolves the target exactly like a normal read: the
caller needs a read grant on the entity, and the document must pass tenant
scope plus record rules — otherwise `404`, never `403`, so membership
cannot be probed. Comments on another tenant's documents are impossible.
The author is always the token user; a client-supplied author or tenant is
never trusted. Editing is author-only (`403` otherwise); deleting is the
author or a Tenant Admin. Comments are never hard-deleted by users.

## Bodies and mentions

- `body` is plain text, 1 to 10,000 characters (a `400` otherwise).
- `mentions` is an optional list of user ids, at most 20; duplicates
  collapse to one. Each id must parse as a UUID, belong to a member of the
  tenant, and that member must be able to read the target document —
  otherwise `400` naming the offending id, so nobody is notified about a
  document they could not open.

## Events

Creating a comment emits `core.Comment.created` (the standard queue);
each mention emits one `core.Comment.mentioned` (the default queue) with:

```json
{
  "comment_id": "…",
  "reference_entity": "crm.Customer",
  "reference_id": "…",
  "mentioned_user_id": "…",
  "author": "…"
}
```

A later notification service or webhook acts on these; the API itself
sends no notifications. Editing emits `core.Comment.updated`, deleting
emits `core.Comment.deleted`.

## Mentionable members

The @mention picker lists people who may read the document — never the
whole tenant, never another tenant:

```http
GET /api/v1/resource/{entity}/{id}/mentionable?q={query}&limit=20
```

The response is `{ "items": [{ "id": "…", "label": "…" }] }` where
`label` is the member's display name (`"Someone"` when unset, so raw
UUIDs never reach the UI). The target resolves exactly like a normal
read (otherwise `404`), candidates are tenant members whose display
names match `q` case-insensitively (blank `q` lists everybody), each
candidate passes the same read check comments themselves use, and at
most `limit` rows come back (`limit` default 20, max 20; out of range
is a `400` naming `limit`, a `q` over 200 characters a `400` naming
`q`). Timeline `actor` objects carry the same `label` when known
(additive: `{ "id": "…", "label": "…" }`, plain `{ "id": "…" }`
otherwise); comment `author` objects carry it too, on list, create
and edit, so the feed can name comment authors without a second call.

## Timeline

Comments appear in the document timeline interleaved with audit items as
`kind: "comment"` (`actor`, `at`, `body`, `mentions`, `edited` flag),
paginated over the same merged `(created_at, id)` keyset. Deleted comments
appear as tombstones (`{"kind": "comment", "deleted": true}`) without body
or mentions, so removed text never leaks. Visibility follows the document:
anyone who may read the document sees its comments.
