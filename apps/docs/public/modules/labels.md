---
title: Label printing
sidebar_position: 12
---

# Label printing

Print labels with text and barcodes from any document or list: an item for the
shelf, the lines of a stock entry for the boxes that just arrived. You get a
PDF for label sheets and ordinary printers, or a ZPL file for a Zebra label
printer.

Labels ship in the optional `labels` module (`standard` includes it). A tenant
that has not enabled the module sees no print button and none of the pages
below. The module comes with common label sizes; the inventory module brings
one label for items and one for stock entries.

## Example: labels for a delivery

Three boxes of staples and two of paper have arrived, and the stock entry is
open.

1. Click **Print labels**. The dialog lists every line of the entry, with the
   quantity of the line as the number of copies: 3 and 2.
2. Choose the **Label size** that is in the printer, for example `50 x 30 mm`.
3. Choose the **Output**: `PDF`, or `ZPL` with the resolution of your label
   printer (203 or 300 dpi).
4. Check the preview. It is drawn from the same layout as the print. Click
   another line to see its label.
5. Correct the copies where needed; `0` leaves a line out. Click **Print**.

The file is made in the background and downloaded when it is ready. If the
dialog is closed earlier, the file waits in the print log. The dialog stops
asking after a minute and a half and says so; the print goes on.

Fixed texts such as "To:", dates and numbers are in the language of the
document, or else of the company, not of the person who prints. The label is
read by others, so it looks the same whoever prints it.

### From a list

**Print labels** above a list takes every row that the list shows with its
filters, on all its pages. Narrow the list first, or set the copies of the
rows you do not need to `0`.

### A partly used sheet

For label sheets the dialog asks for the **First free label** and shows a small
drawing of the sheet. Type the number of the first label that is still there,
counted row by row, or click it in the drawing. On a phone the drawing only
shows which label the number means.

Print sheets at 100 % size. "Fit to page" in the print dialog of the PDF
viewer moves every label.

### Sending a ZPL file to the printer

The ZPL file has to reach the printer unchanged, for example through a raw
printer queue:

```bash
lp -d zebra -o raw labels.zpl
```

Text is sent as a picture, so accented letters such as ő and ű look the same
on every printer, whatever fonts it has. ZPL is for rolls; sheets are printed
as PDF.

## Warnings

The dialog shows what is wrong with a label before you print it.

| Message                                                    | What it means                                                                       |
| ---------------------------------------------------------- | ----------------------------------------------------------------------------------- |
| The text does not fit                                      | The text was cut off at the smallest allowed size. You can still print.             |
| The barcode may be too small to scan                       | The bars are thinner than a scanner needs. Use a larger label or a DataMatrix.      |
| No value for the barcode                                   | The field is empty, so the label has no barcode.                                    |
| The field no longer exists                                 | Its value stays empty. Remove the field from the template.                          |
| Sticks out of the label                                    | A part of the template lies outside this label size.                                |
| The barcode does not fit, or the value cannot be a barcode | An error: this label cannot be printed. Set its copies to `0` or correct the value. |

A wrong EAN-13 check digit is such an error, and the message names the right
digit.

## Limits

One print can have 500 different labels, 1,000 copies of each and 5,000 labels
altogether. Very large labels full of barcodes reach a limit earlier, because
they take long to draw; the dialog then asks you to print fewer rows. A text is
cut after 2,000 characters.

You can have ten prints waiting at the same time.

## The print log

**Administration > Label Print Log** shows who printed what, when, on which
label and how many. You see your own prints and can download their files again;
people who manage templates see everybody's prints, but not their files.

A print that failed says why. One that has waited for half an hour, for example
because the server was down, fails as well: print it again. A print that waits while
personal data is [anonymized](../administration/compliance.md#anonymization) fails for
the same reason, because its labels would show the old values. The log keeps who
printed what, but no printed values.

If you may no longer read one of the printed documents, you cannot download its
labels either.

## Label sizes

**Administration > Label Stock** holds the labels you have on the shelf. A
drawing on the form shows what the measures mean.

- **Roll:** the width and height of one label and the gap between labels. If
  the roll has several labels side by side, enter how many.
- **Sheet:** A4 or Letter, the number of columns and rows, the margins to the
  first label, and the pitch: the distance from the edge of one label to the
  same edge of the next. The packaging of the labels has these numbers.
- **Orientation:** landscape turns the print by 90 degrees, for labels that
  come out of the printer sideways.

Switch on **Disabled** for a size you no longer use. Nobody can print on it then.

## Templates

**Administration > Label Templates** lists what can be on a label. **New
template** and **Copy** show to people who may create templates. A template
belongs to one kind of document and works for several label sizes.

Templates that come with a module can be changed. JustERP keeps only what you
changed, so an update of the module still reaches the rest of the template.
**Reset** goes back to the original.

### Changing a template

1. Open the template. On the left is what is on the label, on the right a
   preview with your newest document.
2. Click a part to change it, or add a **Field**, **Barcode**, **Text**,
   **Line** or **Box**.
3. For a field, pick it from the list, or type a calculation such as
   `doc.qty * 2`.
4. Click **Save**.

**One label or many:** a template gives one label per document, or one per line
of a table such as the lines of a stock entry. **Suggested number of copies**
can name a field, for example the quantity.

### Position

Every part is placed from an edge or from the centre, in millimetres. A
barcode placed 2 mm **from the bottom** stays at the bottom on every label
size, and **Full width** follows the width of the label.

What must still differ on one size can be changed for that size alone: choose
the label size above the preview, switch on **Change only the … label** and
make the change. It is marked with "Differs on this size".

### Text that is too long

**Shrink down to** makes long text smaller, but not smaller than the size you
give. **Break into lines** wraps it, and **Lines at most** limits how many. What
still does not fit is cut off, with a warning.

### Which barcode

| Kind       | Use it for                                                                 |
| ---------- | -------------------------------------------------------------------------- |
| Code 128   | Item codes and document numbers: letters without accents, digits, signs    |
| EAN-13     | Product numbers with 13 digits                                             |
| DataMatrix | The same on small labels; needs a scanner that reads two-dimensional codes |
| QR code    | Longer text and links, read by phones                                      |

## Who may do what

| To                             | A role needs                                                                          |
| ------------------------------ | ------------------------------------------------------------------------------------- |
| Print labels                   | **Read** and **Print** on Label Template and on the document, **Read** on Label Stock |
| Change templates               | **Write** on Label Template (**Create** and **Delete** for new and unwanted ones)     |
| Change label sizes             | **Write**, **Create** and **Delete** on Label Stock                                   |
| See the print log of everybody | **Write** on Label Template                                                           |

Tenant Admin and Stock Manager manage templates and sizes. The manager and user
roles of stock, purchasing and sales may print with every template, so for them
the document decides: whoever may read and print an item can print its label.
Any other role, for example one you made yourself, first needs **Read** and
**Print** on Label Template and **Read** on Label Stock.

A label never shows more than the person who prints it may see. A field that is
hidden from them stays empty, also when it comes from a linked document, and
the dialog names it. The preview follows the same rules.

## Not available yet

Labels are downloaded as a file. JustERP does not send them to a printer by
itself, and ZPL is the only printer language.
