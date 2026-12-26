---
title: Shipping label templates
---

# Shipping label templates

A module can bring labels for its own documents: put one YAML file per label
into `metadata/labels/`. The optional `labels` module finds and prints them.

Do not add `labels` to `depends`. The files are data; in a build without the
`labels` module nothing reads them. The user side is described in
[Label printing](../modules/labels.md).

## Example

`modules/inventory/metadata/labels/item.yaml`, shortened:

```yaml
# yaml-language-server: $schema=../../../../schemas/label.schema.json
name: item
title: { en: Item label, hu: Cikkcímke }
entity: inventory.Item
elements:
  - id: item_name
    type: field
    value: doc.item_name
    anchor_x: stretch
    x: 2
    margin_end_x: 2
    y: 2
    height: 10
    font_size: 12
    min_font_size: 7
    wrap: true
    max_lines: 2
  - id: item_code
    type: barcode
    symbology: code128
    value: doc.item_code
    anchor_x: stretch
    anchor_y: bottom
    x: 1
    margin_end_x: 1
    y: 1.5
    height: 13
sizes:
  32x25:
    item_code: { symbology: datamatrix, height: 11, align: left }
```

`name` is the file name without `.yaml`. With the module in front it is the key
of the template, `inventory.item`, which tenants' changes refer to: do not
rename a file you have released.

The schema `schemas/label.schema.json` completes and checks the file in your
editor. A file with a mistake is not skipped: reading the templates fails with
the file and the field in the message, as do the tests of the `labels` module.

## Who can print it

Printing a label needs `read` and `print` on the entity of the template.
Without the grant the **Print labels** button does not appear. The `labels`
module cannot give it, so your module must, in its `metadata/permissions.yaml`:

```yaml
permissions:
  - entity: inventory.Item
    role: Stock User
    permlevel: 0
    read: true
    print: true
```

The role also needs `read` and `print` on `labels.LabelTemplate` and `read` on
`labels.LabelStock`. The manager and user roles of stock, purchasing and sales
have them. For another role an administrator adds them on the permissions page;
your module cannot, because it does not depend on `labels`.

## One label per document or per line

Without `rows` a document gives one label, and `doc` is the document. With
`rows` it gives one label per line of that child table: `doc` is the line and
`doc.parent` the document.

```yaml
entity: inventory.StockEntry
rows: lines
quantity: doc.qty
```

`quantity` is the number of copies the print dialog suggests, rounded up.

## Values

`value` and `quantity` are expressions of the shared expression language (see
[Definition of a module](./definition.md)). Links can be followed:
`doc.item.item_code` reads the item of a line.

Values are read with the rights of the person who prints. A field they may not
read gives an empty value, never an error, so a label must still make sense
without it.

`text`, `prefix` and `suffix` take one text, or one per language as in
`{ en: "To: ", hu: "Ide: " }`. The language is the one of the document if it
has a `language` field, otherwise the one of the company, so labels look the
same whoever prints them.

## Elements

Lengths are millimetres, font sizes points.

| Type      | Its own properties                                                                  |
| --------- | ----------------------------------------------------------------------------------- |
| `text`    | `text`                                                                              |
| `field`   | `value`, `prefix`, `suffix`                                                         |
| `barcode` | `value`, `symbology` (`code128`, `ean13`, `qr`, `datamatrix`), `show_text`, `align` |
| `line`    | `thickness`; the longer side of the box is the direction                            |
| `box`     | `thickness`                                                                         |

`text` and `field` also take `font_size`, `min_font_size` (the text shrinks
down to it), `bold`, `align`, `valign`, `wrap` and `max_lines`.

Every element has an `id` that is unique in the file. Tenants' changes refer to
it, so keep it stable. `hidden: true` leaves an element out, which is useful for
one that only some sizes show.

## Position

`anchor_x` is `left`, `center`, `right` or `stretch`; `anchor_y` is `top`,
`middle`, `bottom` or `stretch`. `x` and `y` are the distance from that edge
inwards, or from the centre to the right and down. With `stretch`, `x` and
`margin_end_x` (`y` and `margin_end_y`) are the margins on both sides.

Prefer anchors and `stretch` to fixed positions: the same template then fits
labels you have never seen.

`sizes` changes properties of elements for one label size, named by its width
and height as a person reads the label: `50x30`, `63.5x38.1`. `id` and `type`
cannot be changed there.

## What happens to tenants' changes

A tenant's changes are stored as a layer of differences by element `id`, on top
of the file. When you release a new version:

- properties the tenant did not touch follow your file;
- elements you add appear, elements you remove disappear;
- if the result is no longer valid, the original is used and the template page
  says why.

## Testing

Check the template on every size it is meant for. `layout_label` returns the
finished label with its problems, without a database:

```python
from erp_labels.layout import layout_label
from erp_labels.model import parse_stock
from erp_labels.shipped import shipped_templates

template = shipped_templates()["inventory.item"].definition
stock = parse_stock({"width_mm": 50, "height_mm": 30})
label = layout_label(
    template, stock, {"item_name": "Staples", "item_code": "WIDGET-001", "uom": "box"}
)
assert not label.issues
```

The values are keyed by element `id`. Such a test belongs to the tests of the
`labels` module or to a test that skips when `erp_labels` is not installed;
module code never imports another module.
