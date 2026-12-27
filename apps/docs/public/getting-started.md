---
title: Getting started
sidebar_position: 2
---

JustERP is a multi-tenant ERP: one installation serves many tenants
(companies or organizations), and every record belongs to exactly one
tenant. You only ever see your own tenant's data.

## Signing in

Open the app and sign in with your email and password on the
**Sign in to JustERP** page. After signing in you land on the Companies
list — or on the page you were trying to visit, if a link sent you to
sign in first. Signing out is in the user menu at the top right.

Your login is created by whoever provisions your tenant — ask your tenant
admin if you need an account.

## Tenants and the tenant switcher

If you belong to more than one tenant (for example a demo tenant and your
company's tenant), switch between them from the user menu: choose
**Switch company**, pick the tenant, and confirm. The app reloads its data
so no record from the previous tenant survives the switch. Switching to a
tenant you are not a member of is refused and never signs you out.

## The app layout

- **Sidebar rail (left).** Navigation: Home plus one entry per record type
  your enabled modules provide (for example Companies and Customers). On
  narrow screens the rail collapses; use the menu button to open it.
- **Home page.** Shows **Your apps** — one tile per record type, labeled
  with the record type and its section — and an **Overview** with up to
  two charts. Each chart covers one of your first record types that has a
  choice field (such as customer status): it groups your records by that
  field and shows live counts, titled like “Customers by Status” — a ring
  when there are up to six values, bars when there are more. When there
  is nothing to summarize, the Overview says “Charts will appear here
  when there is data to summarize.”
- **Top bar.** Breadcrumb for where you are, a “Search or jump to…” box
  that opens the command palette (marked `⌘K`), the theme
  control, and the user menu.
- **Command palette.** Press `Ctrl+K` (or `⌘K` on macOS) to open the
  command palette: start typing to jump to a page or to a **New …** action
  that opens a blank form (every list also has its own **New** button —
  see [Working with documents](working-with-documents.md)). `Esc` closes it; arrow keys and `Enter` pick a
  result.
- **Theme.** The sun/moon control in the top bar switches between light,
  dark, and system themes. Your choice is remembered on the device.
- **Mobile.** On phones the sidebar opens from the menu button, and a bar
  at the bottom has Home, Apps, Search, Alerts and Me. Lists and document
  rows become cards. You can also install JustERP like an app: see
  [JustERP on a phone](installing-the-app.md).

## Where to get help

This site is the help. Start with
[Working with documents](working-with-documents.md) to learn lists and
forms. The Help entry in the sidebar is a placeholder in this build —
it tells you the feature is not available rather than doing nothing.
The sidebar shows a **Settings** area only when an enabled app has a
settings page (a record type that has exactly one record for the whole
workspace, which opens straight as a form with no list). None of the
bundled apps has one yet.
