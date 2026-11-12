---
title: Tenant themes
sidebar_position: 4
---

Tenant Admins can rebrand the app for their tenant — brand colors, corner
radius, and shadows — without a deploy. The theme editor shows a live
preview in both light and dark mode, warns about low-contrast pairs with
a one-click fix, and blocks saving until every rule passes. Every user of
your tenant gets the saved theme; other tenants never see it.

## Opening the theme editor

Choose your avatar menu, then **Theme** (visible to Tenant Admins only),
or open `/app/admin/theme` directly.

## Tenant and company scope

The **Scope** picker at the top of the editor switches between the
**tenant theme** (every company) and one **company layer** (that
company only, first 100 shown). A company layer stores only the tokens you change: the
preview merges your layer over the tenant theme, and saving validates
that merged result, so both agree on what the company's users will
see. Tokens you leave empty inherit the tenant theme; **Reset to
default** on a company scope clears the whole layer. Saving a company
scope with no changed tokens clears it too.

Every user sees their own company's layer automatically: the app
applies the layer of the user's default company (set on their profile)
over the tenant theme. Users without a company, and companies without
a layer, get the tenant theme unchanged.

## Editing the draft

- **Identity** — the theme name and id. The id scopes the CSS to your
  tenant (something short and lowercase, for example `acme`).
- **Brand colors** — pickers for the brand tokens (`primary`,
  `highlight`, `sidebar`, and the status colors). Each token takes a hex
  color for light mode and one for dark mode, or an alias such as
  `{primary}` that follows another token. The swatch opens the system
  color picker; the text field next to it accepts any hex or alias and is
  fully keyboard-usable. **Reset** on a token drops it back to the
  default.
- **Corner radius** — the **Sharp**, **Balanced**, and **Round** presets
  rewrite every radius token at once; the individual middle-radius value
  is shown for reference.
- **Shadows** — **None**, **Soft**, **Default**, and **Strong** presets
  rewrite every shadow token at once.

The **live preview** below the form renders real components — buttons,
badges, an input, a table, an alert card, a dialog, and body copy — in
both modes, repainted on every keystroke.

## Contrast checks

The **Contrast checks** panel lists every failing pair with its measured
ratio and the required minimum (body text needs 4.5:1, focus rings and
charts need 3:1). Each failure carries a **Use …** button that applies
the most readable candidate color. While any grammar or contrast rule
fails, **Save theme** stays disabled — a failing theme can never be
saved by accident.

## Import and export

**Import** reads a theme JSON file (the same shape the API accepts);
unknown keys survive the round trip and the live validator flags
whatever the engine rejects. **Export** downloads the current draft so
you can keep it in version control or move it between tenants.

## Brand assets

The **Brand assets** section on the same page uploads the tenant **logo**
(shown in the app shell next to the tenant name) and **favicon** (the
browser tab icon). Both accept PNG, JPEG, WebP or ICO files only — SVG
is refused with an explanation — and both are size-capped (logo 256
KiB, favicon 64 KiB) and dimension-capped (2048 px per side). Uploading
replaces the previous file; removing it restores the default (tenant
name, browser icon).

With a company scope selected the uploads apply to that company only:
a company logo overrides the tenant logo for that company's users, and
removing it falls back to the tenant file (the editor marks inherited
files as such). Letterheads pick the same layering automatically.

## Light, dark, and system

The mode switcher in the app header cycles **light**, **dark**, and
**system** (which follows the operating system). Your choice is stored
per user, so it follows you across devices and never affects anyone
else's view.

## Limits

- Only plain design tokens are accepted: hex colors (`#rgb` or
  `#rrggbb`), numeric lengths with whitelisted units, strict box
  shadows, and plain font stacks. Anything that could inject CSS —
  `url(`, `expression(`, semicolons, braces, comments, `@import`,
  backslashes, control characters — is rejected, on the client and on
  the server.
- Reading the theme needs any signed-in tenant member; saving or
  resetting it needs the Tenant Admin role — anything else gets a 403.
- Theme changes are audited like every other customization, and themes
  travel with [config-as-code exports](../modules/config-as-code.md) so
  a tenant's brand moves between environments with everything else.
- Print formats can use the brand in letterheads through the `theme`
  template variable (`theme.colors.primary` and friends, plus the logo
  as a `theme.logo` data URI). Notification emails render the tenant
  brand through the same `theme` variable automatically.
