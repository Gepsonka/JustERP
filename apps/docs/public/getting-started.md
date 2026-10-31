---
title: Getting started
sidebar_position: 2
---

JustERP is a multi-tenant ERP: one installation serves many tenants
(companies or organizations), and every record belongs to exactly one
tenant. You only ever see your own tenant's data.

## Signing in

Open the app and sign in with your email and password on the
**Sign in to JustERP** page. After signing in you land on the Home page.
Signing out is in the user menu at the top right.

Your login is created by whoever provisions your tenant — ask your tenant
admin if you need an account.

## Tenants and the tenant switcher

If you belong to more than one tenant (for example a demo tenant and your
company's tenant), switch between them from the user menu: choose
**Switch tenant**, pick the tenant, and confirm. The app reloads its data
so no record from the previous tenant survives the switch. Switching to a
tenant you are not a member of is refused and never signs you out.

## The app layout

- **Sidebar rail (left).** Navigation: Home plus one entry per record type
  your enabled modules provide (for example Companies and Customers). On
  narrow screens the rail collapses; use the menu button to open it.
- **Home page.** Shows **Your apps** — one tile per record type, grouped by
  section — and an **Overview** with up to two charts summarizing the first
  list on each app (for example customers by status). If there is nothing
  to chart yet, the Overview says so.
- **Top bar.** Breadcrumb for where you are, a search trigger, the theme
  control, and the user menu.
- **Command palette.** Press `Ctrl+K` (or `⌘K` on macOS) to open the
  command palette: start typing to jump to a page or to a **New …** action
  that opens a blank form. `Esc` closes it; arrow keys and `Enter` pick a
  result.
- **Theme.** The sun/moon control in the top bar switches between light,
  dark, and system themes. Your choice is remembered on the device.
- **Mobile.** On phones the sidebar becomes a bottom bar with Home, Apps,
  Search, Alerts, and Me. Lists become cards; wide tables stay usable
  without overflowing a 375px screen.

## Where to get help

This site is the help. Start with
[Working with documents](working-with-documents.md) to learn lists and
forms. The Settings button in the sidebar and the Help entry are
placeholders in this build — they tell you the feature is not available
rather than doing nothing.
