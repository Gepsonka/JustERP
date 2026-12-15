---
title: "Attachments and file storage"
---

# Attachments and file storage (`ARCHITECTURE.md` §20)

Files on any document, with no per-entity code. A file belongs to a
parent document through `parent_entity` (the entity key, e.g.
`crm.Customer`) plus `parent_id` (the document id), optionally scoped to
one field (`field_name`, e.g. `files`, or `NULL` for the plain
Attachments section). Files live in the `core.attachment` table
(migration `0036_attachments.sql`) and their bytes in RustFS/S3, so they
get tenant-scoped queries, composite tenant keys, and per-tenant cleanup for free. `image`
fields (one picture) and `attachment` fields (many files) are virtual
metadata types: the document row only carries attachment ids, never
bytes.

## Key scheme

Storage keys are tenant-namespaced with a server-generated component and
never contain the user's filename:

```
t/{tenant_id}/{entity}/{document_id}/{uuid4hex}{ext}
```

`{ext}` is the lower-cased filename extension, kept only when it matches
`\.[a-z0-9]{1,10}`. Directory components, path separators, control
characters, and directionality overrides are stripped from the stored
display name at request time (`sanitize_filename`), and the same name is
sent back RFC 5987-encoded in the download `Content-Disposition`.

## Endpoints

| Method & path                                                                | Purpose                        | Success | Notes                                                                           |
| ---------------------------------------------------------------------------- | ------------------------------ | ------- | ------------------------------------------------------------------------------- |
| `POST /api/v1/resource/{entity}/attachments/uploads`                         | Request an upload (new record) | `201`   | Write _or_ create grant; `parent_id` stays `NULL` until the document is created |
| `POST /api/v1/resource/{entity}/{document_id}/attachments/uploads`           | Request an upload              | `201`   | Write grant on the parent                                                       |
| `POST /api/v1/resource/{entity}/attachments/{attachment_id}/finalize`        | Finalize after the PUT         | `200`   | Verifies size, checksum, and image magic bytes                                  |
| `GET /api/v1/resource/{entity}/{document_id}/attachments?limit=&field_name=` | List files on a document       | `200`   | `limit` default 100, max 200; `field_name` optional                             |
| `GET /api/v1/resource/{entity}/attachments/{attachment_id}`                  | One file + fresh download URL  | `200`   |                                                                                 |
| `DELETE /api/v1/resource/{entity}/attachments/{attachment_id}`               | Delete                         | `204`   | Soft delete; purged later                                                       |

Requesting an upload declares `filename`, `size`, and `content_type` and
returns `{ id, status: "pending", upload_url, expires_in, filename }`.
The browser PUTs the bytes straight to `upload_url` (the signature binds
the declared content type, so the PUT must send the same
`Content-Type`), then calls finalize with the optional SHA-256 checksum.
Finalize checks the stored object exists with the declared size and
checksum and, for `image` fields, sniffs the magic bytes (PNG, JPEG,
GIF, WebP only — anything else is `400`). A pending upload that is never
finalized is cleaned up by the worker job.

## Authorisation

Permissions are inherited from the parent document and checked by the
engine on every call, with the same record rules (and user permissions)
as reading the parent:

- upload: write on the parent — or create-or-write when the document is
  being created (the row is parentless until the create claims it);
- finalize: the parent visible under the caller's write filter;
- list and download: read on the parent;
- delete: write on the parent.

Another tenant's attachment id returns `404`, exactly like a missing id —
no existence leak. The API never returns a storage key, bucket name, or
internal URL, only short-lived presigned URLs (see limits below).

## Limits

| Setting (env)                                                                 | Default                                                                                     | Meaning                                                                 |
| ----------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------- |
| `S3_ENDPOINT_URL`, `S3_BUCKET`, `S3_ACCESS_KEY`, `S3_SECRET_KEY`, `S3_REGION` | dev compose values in `.env.example`                                                        | S3-compatible storage; the API creates the bucket at boot (best-effort) |
| `ATTACHMENTS_MAX_BYTES`                                                       | 25,000,000 (25 MB)                                                                          | Largest single file                                                     |
| `ATTACHMENTS_ALLOWED_TYPES`                                                   | PDF, Office, zip, `application/octet-stream`, plain text, CSV, HTML, PNG/JPEG/GIF/WebP, SVG | General allow-list (comma-separated override)                           |
| `ATTACHMENTS_IMAGE_TYPES`                                                     | PNG, JPEG, GIF, WebP                                                                        | `image` fields accept only these raster types (never SVG/HTML)          |
| `ATTACHMENTS_URL_EXPIRY_SECONDS`                                              | 900 (15 min)                                                                                | Presigned upload/download URL lifetime                                  |
| `ATTACHMENTS_PENDING_TTL_HOURS`                                               | 24                                                                                          | How long a `pending` upload waits for finalize/claim                    |
| `ATTACHMENTS_RETENTION_DAYS`                                                  | 30                                                                                          | How long a soft-deleted file is kept before the hard purge              |
| `ATTACHMENTS_CLEANUP_BATCH`                                                   | 500                                                                                         | Rows touched per cleanup run, per category                              |

The declared content type is never trusted for rendering: every
download URL carries `Content-Disposition: attachment`, so files
(including HTML and SVG) download instead of executing — nothing is
ever served inline from the app origin.

## Cleanup job

`core.attachment_cleanup` (`apps/worker/src/erp_worker/attachments.py`,
daily `0 5 * * *`, fanned out per active tenant) hard-purges, bounded and
idempotently: `pending` rows older than the TTL, `attached` rows whose
parent document is gone (resolved through `meta.entity`; unknown or
inactive entities are skipped, never purged blind), and soft-deleted rows
past the retention window. The storage object is deleted before its row;
a storage failure skips the row for the next run instead of leaking an
orphan object. The job runs on the handler's tenant-scoped engine
transaction and binds the tenant in every query, and it skips gracefully
when S3 is not configured.

## Testing

Unit and API tests use a tiny in-process S3 fake (the calls the engine
uses: presign, head, ranged get, delete) — no network, no RustFS. One
integration test runs against a real server only when `S3_TEST_ENDPOINT`
is set (the review environment starts RustFS for this).
