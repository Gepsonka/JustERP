"""The one look of all shipped documents (issue #526).

A module that ships a format says what its document shows: the heading, the
other party, the facts, the lines, the taxes and the totals. This file turns
that :class:`Layout` into the template of the format, so invoices, orders and
receipts look alike and a change of the look is made here only. The template is
ordinary Jinja, stored with the format, and the tenant may edit it.

What every template made here keeps to:

- An amount is a stored field of the document, printed with all its digits, and
  without a currency when the person may not see which. The only calculation is
  the exact difference of two of them (``less``).
- A value that is missing, empty or hidden from the person who prints takes its
  label with it; a column no line has is left out.
- Texts come from ``texts`` (:func:`print_texts`), in the language of the
  document.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Final, Literal, NotRequired, TypedDict

from erp_core.i18n import DEFAULT_LANGUAGE, fallback_chain, load_module_catalog

__all__ = [
    "DOCUMENT_CSS",
    "Address",
    "Field",
    "Layout",
    "Lines",
    "Party",
    "Payment",
    "document_template",
    "print_texts",
]

_SHARED: Final = "printing.document."

type Kind = Literal[
    "text",
    "option",
    "date",
    "country",
    "money",
    "deduction",
    "base_money",
    "number",
    "percent",
    "tax_rate",
    "exchange_rate",
    "link",
]


class Field(TypedDict):
    """One value: ``label`` is Jinja, such as ``texts.due_date``."""

    label: str
    field: str
    kind: NotRequired[Kind]
    #: Jinja: shown only when it holds, besides having a value.
    when: NotRequired[str]
    #: In a column: the field with the unit, printed beside the number.
    unit: NotRequired[str]
    #: Of a ``money`` field: the stored amount that is taken off it.
    less: NotRequired[str]


class Address(TypedDict):
    """The fields of an address; the place is one line, such as ``1011 Budapest``."""

    street: Sequence[str]
    postal_code: str
    city: str
    country: str


class Party(TypedDict):
    """One side of the document: the name, the address, ``fields`` and ``contact``."""

    label: str
    field: str
    kind: NotRequired[Literal["text", "link"]]
    address: NotRequired[Address]
    fields: NotRequired[Sequence[Field]]
    #: Fields that need no label, such as an email address; they share a line. Those
    #: of the company have the whole width, below the head of the page.
    contact: NotRequired[Sequence[str]]


class Payment(TypedDict):
    """Where to pay; ``when`` is Jinja, as for a :class:`Field`."""

    title: str
    fields: Sequence[Field]
    when: str


class Lines(TypedDict):
    """A child table; ``when`` of a column may ask about all ``lines``."""

    field: str
    columns: Sequence[Field]
    title: NotRequired[str]


class Layout(TypedDict):
    """What a document shows, from top to bottom."""

    heading: str
    subheading: NotRequired[str]
    #: Our own company as the document stores it, for the head of the page. Only a
    #: draft, which stores none yet, then has the name of the tenant there.
    company: NotRequired[Party]
    party: NotRequired[Party]
    facts: Sequence[Field]
    lines: NotRequired[Lines]
    #: The child table with one row per tax rate.
    taxes: NotRequired[str]
    #: The last one is the sum of the document.
    totals: NotRequired[Sequence[Field]]
    #: What follows the totals, such as the amount still due.
    after_totals: NotRequired[Sequence[Field]]
    payment: NotRequired[Payment]
    notes: NotRequired[Field]


#: Added to every print. All of it hangs on ``print-`` classes, so the templates
#: tenants write keep their look. The accent is the primary colour of the theme.
#: No ``>``: the sanitizer escapes it.
DOCUMENT_CSS: Final = """
@page { @bottom-left { content: string(print-document);
  font-family: sans-serif; font-size: 8pt; } }
.print-number { string-set: print-document content(); }
.print-document { font-size: 9.5pt; line-height: 1.4; }
.print-document h1 { margin: 0; font-size: 19pt; line-height: 1.2; color: var(--print-accent); }
.print-document h2 { margin: 6mm 0 1mm; font-size: 10.5pt; }
.print-document p { margin: 0; }
.print-letterhead, .print-parties { display: table; width: 100%; table-layout: fixed; }
.print-head { padding-bottom: 4mm; border-bottom: 1.2pt solid var(--print-accent); }
.print-half { display: table-cell; vertical-align: top; overflow-wrap: anywhere; }
.print-half + .print-half { padding-left: 6mm; }
.print-letterhead .print-right { text-align: right; }
.print-letterhead img { max-width: 60mm; max-height: 18mm; }
.print-contact { display: inline-block; max-width: 100%; margin-right: 3mm; }
.print-tenant { font-size: 12pt; font-weight: bold; overflow-wrap: anywhere; }
.print-number { font-size: 11pt; }
.print-parties { margin: 5mm 0; }
.print-printed-at { margin: 0; font-size: 8pt; }
.print-label { font-size: 8pt; }
.print-name { font-weight: bold; overflow-wrap: anywhere; }
.print-facts th, .print-facts td { padding: 0.3mm 0; text-align: right; }
.print-facts th { padding-right: 4mm; font-weight: normal; text-align: left; }
.print-document .print-notice {
  margin-top: 4mm; padding: 2mm 3mm; border: 1.2pt solid; font-weight: bold; }
.print-lines { margin-top: 2mm; }
.print-lines th { padding: 1.5mm 1.5mm; border-bottom: 0.8pt solid; font-size: 8.5pt; }
.print-lines td { padding: 1.5mm 1.5mm; border-bottom: 0.3pt solid; vertical-align: top; }
.print-lines th, .print-lines td { text-align: left; overflow-wrap: anywhere; }
.print-lines .print-value { text-align: right; white-space: nowrap; overflow-wrap: normal; }
.print-end { break-before: avoid; break-inside: avoid; }
.print-sums { margin-top: 5mm; break-inside: avoid; }
.print-lines .print-wrap { white-space: normal; }
.print-lines .print-long { display: inline-block; width: 26mm; overflow-wrap: anywhere; }
.print-totals { width: 60%; margin: 4mm 0 0 auto; }
.print-totals th { padding: 0.8mm 1.5mm; font-weight: normal; text-align: left; }
.print-totals td { padding: 0.8mm 1.5mm; text-align: right; white-space: nowrap; }
.print-totals .print-sum th, .print-totals .print-sum td {
  border-top: 0.8pt solid; border-bottom: 0.8pt solid; font-size: 11.5pt; font-weight: bold; }
.print-payment { margin-top: 6mm; break-inside: avoid; overflow-wrap: anywhere; }
.print-notes { margin-top: 6mm; white-space: pre-line; overflow-wrap: anywhere; }
"""

_MONEY: Final = """\
{#- An amount as it is stored, in the currency of the document. -#}
{%- macro money(amount) -%}
  {%- if doc.currency_code|default('') -%}
    {{ amount|format_currency(doc.currency_code) }}
  {%- else -%}
    {{ amount|format_number(none) }}
  {%- endif -%}
{%- endmacro -%}
"""

#: The applied rate is stored since #526. For an invoice from before, which stored
#: no rate that came from a category, it is looked up in the tax rows, and only
#: where one row alone can be meant. A reverse charge has a rate too, but the
#: invoice does not charge it, so its name is printed and not the rate.
_TAX_RATE: Final = """\
{#- The tax rate of a line; its category, or nothing, where the document does not tell. -#}
{%- macro tax_rate(line) -%}
  {%- set applied = line.applied_tax_rate|default(none) -%}
  {%- set category = line.tax_category|default('') or '' -%}
  {%- set same = taxes|selectattr('tax_category', 'defined')
        |selectattr('tax_category', 'equalto', category)|list if category else [] -%}
  {%- set untaxed = taxes|selectattr('tax_code', 'defined')
        |selectattr('tax_code', 'equalto', 'simple-0')|list -%}
  {%- set reversed = taxes|selectattr('reverse_charge', 'defined')
        |selectattr('reverse_charge')|list -%}
  {%- if applied is not none and line.reverse_charge is defined -%}
    {{ texts.reverse_charge if line.reverse_charge else percent(applied) }}
  {%- elif applied is not none -%}
    \u2013
  {%- elif taxes|length == 1 or same|length == 1 -%}
    {%- set tax = taxes[0] if taxes|length == 1 else same[0] -%}
    {{ texts.reverse_charge if tax in reversed else percent(tax.rate|default(none)) }}
  {%- elif line.tax_rate|default(0)|float != 0 and not reversed -%}
    {{ percent(line.tax_rate) }}
  {%- elif untaxed -%}
    {{ percent(untaxed[0].rate|default(none)) }}
  {%- else -%}
    {{ category or '\u2013' }}
  {%- endif -%}
{%- endmacro -%}
"""

_PERCENT: Final = """\
{%- macro percent(rate) -%}
  {%- if rate is not none %}{{ rate|format_number(none) }}%{% endif -%}
{%- endmacro -%}
"""

_LETTERHEAD: Final = """\
<div class="print-head">
<div class="print-letterhead">
  <div class="print-half">
    {%- if theme.logo|default(none) %}<img src="{{ theme.logo }}" alt="">{% endif %}
COMPANY  </div>
  <div class="print-half print-right">
    <h1>{{ HEADING }}</h1>
    <p class="print-number">{{ doc.name|default('') }}</p>
SUBHEADING  </div>
</div>
CONTACT</div>
{%- if doc.docstatus|default(0) == 2 %}
<p class="print-notice">{{ texts.cancelled_notice }}</p>
{%- elif doc.docstatus|default(1) == 0 and format.submittable %}
<p class="print-notice">{{ texts.draft_notice }}</p>
{%- endif %}
"""

_TENANT: Final = '    <p class="print-tenant">{{ tenant.name }}</p>\n'

_TAXES: Final = """\
{%- if taxes %}
<table class="print-lines">
  <thead><tr>
    <th>{{ texts.tax_rate }}</th>
    <th class="print-value">{{ texts.taxable_base }}</th>
    <th class="print-value">{{ texts.tax }}</th>
  </tr></thead>
  <tbody>
  {%- for tax in taxes %}
  <tr>
    {%- set reason = tax.exemption_reason|default('') or '' %}
    {%- set reverse = tax.reverse_charge|default(false) %}
    <td>
      {%- if not (reverse and texts.reverse_charge|lower in reason|lower) %}
      {{- texts.reverse_charge if reverse else percent(tax.rate|default(none)) }}
      {%- if reason %} \u2013 {% endif %}
      {%- endif %}{{ reason }}</td>
    <td class="print-value">{{ money(tax.taxable_base|default(none)) }}</td>
    <td class="print-value">
      {%- if reverse %}{{ texts.reverse_charge }}
      {%- elif tax.reverse_charge is defined %}{{ money(tax.tax_amount|default(none)) }}
      {%- endif %}</td>
  </tr>
  {%- endfor %}
  </tbody>
</table>
{%- endif %}
"""

#: How each kind of value is written; ``{}`` is the value.
_KINDS: Final[Mapping[str, str]] = {
    "text": "{{{{ {} }}}}",
    "date": "{{{{ {}|format_date }}}}",
    "country": "{{{{ {}|country_name }}}}",
    "money": "{{{{ money({}) }}}}",
    "deduction": "{{{{ money(0|minus({})) }}}}",
    "base_money": "{{{{ {}|format_currency(doc.base_currency) }}}}",
    "number": "{{{{ {}|format_number(none) }}}}",
    "percent": "{{{{ percent({}) }}}}",
    # The title of the linked record, never its id.
    "link": "{{{{ titles[{}] }}}}",
    "exchange_rate": (
        "1 {{{{ doc.currency_code }}}} = {{{{ {}|format_number(none) }}}}"
        " {{{{ doc.base_currency }}}}"
    ),
}
#: These say something only between two known, different currencies.
_BETWEEN_CURRENCIES: Final = frozenset({"exchange_rate", "base_money"})
_FOREIGN_CURRENCY: Final = (
    "doc.currency_code|default('') and doc.base_currency|default('')"
    " and doc.currency_code != doc.base_currency"
)
#: The words of these may take two lines, to leave room for the first column.
_WRAPPED: Final = frozenset({"tax_rate"})
#: A unit with more characters than this is broken, or it would push out the amounts.
_LONG_UNIT: Final = 16
#: Notes with more characters or lines may go on over the pages after the totals.
_LONG_NOTES: Final = 1000
_MANY_LINES: Final = 10
#: Kinds that stand on the right in a table.
_ON_THE_RIGHT: Final = frozenset({"money", "number", "percent", "tax_rate"})


def _written(item: Field, owner: str) -> str:
    """The Jinja that prints ``item`` of ``owner`` (``doc`` or ``line``)."""
    kind, value = item.get("kind", "text"), f"{owner}.{item['field']}"
    if kind == "tax_rate":
        return f"{{{{ tax_rate({owner}) }}}}"
    if kind == "option":
        return f"{{{{ (texts.options.{item['field']}|default({{}}))[{value}]|default({value}) }}}}"
    if "less" in item:
        value += f"|minus({owner}.{item['less']})"
    return _KINDS[kind].format(value)


def _has_value(item: Field, owner: str) -> str:
    """Jinja: whether ``owner`` has the value of ``item`` and the reader may see it."""
    value = f"{owner}.{item['field']}|default('')"
    return f"{value} in titles" if item.get("kind") == "link" else f"{value} not in ('', none)"


def _only_with_a_value(item: Field, text: str) -> str:
    """``text``, when the document has the value of ``item`` and shows it."""
    condition = _has_value(item, "doc")
    if item.get("kind") in _BETWEEN_CURRENCIES:
        condition += f" and {_FOREIGN_CURRENCY}"
    if "when" in item:
        condition += f" and ({item['when']})"
    return f"{{%- if {condition} %}}\n{text}\n{{%- endif %}}\n"


def _rows(items: Sequence[Field], *, last_is_sum: bool = False) -> str:
    rows = []
    for number, item in enumerate(items, start=1):
        css = ' class="print-sum"' if last_is_sum and number == len(items) else ""
        rows.append(
            _only_with_a_value(
                item,
                f"<tr{css}><th>{{{{ {item['label']} }}}}</th><td>{_written(item, 'doc')}</td></tr>",
            )
        )
    return "".join(rows)


def _labelled(items: Sequence[Field]) -> str:
    """One line for each value: ``Tax number: 12345``."""
    return "".join(
        _only_with_a_value(item, f"<p>{{{{ {item['label']} }}}}: {_written(item, 'doc')}</p>")
        for item in items
    )


def _in_one_line(fields: Sequence[str], css: str = "") -> str:
    """The values the document has of ``fields``; with ``css`` each stays in one piece."""
    values = ", ".join(f"doc.{field}|default('')" for field in fields)
    line = "{{ values|join(' ') }}"
    if css:
        line = (
            f'{{% for value in values %}}<span class="{css}">{{{{ value }}}}</span> {{% endfor %}}'
        )
    return (
        f"{{%- set values = [{values}]|select|list %}}\n"
        f"{{%- if values %}}<p>{line}</p>{{% endif %}}\n"
    )


def _side(party: Party, *, css: str) -> str:
    """One side of the document; a value it lacks leaves no gap."""
    name: Field = {
        "label": party["label"],
        "field": party["field"],
        "kind": party.get("kind", "text"),
    }
    parts = [
        _only_with_a_value(
            name,
            f'<p class="print-label">{{{{ {party["label"]} }}}}</p>\n'
            f'<p class="{css}">{_written(name, "doc")}</p>',
        )
    ]
    if "address" in party:
        address = party["address"]
        country: Field = {"label": "", "field": address["country"], "kind": "country"}
        parts += [_in_one_line([field]) for field in address["street"]]
        parts.append(_in_one_line([address["postal_code"], address["city"]]))
        parts.append(_only_with_a_value(country, f"<p>{_written(country, 'doc')}</p>"))
    parts.append(_labelled(party.get("fields", ())))
    return "".join(parts)


def _contact(party: Party) -> str:
    return _in_one_line(party["contact"], "print-contact") if "contact" in party else ""


def _letterhead(layout: Layout) -> str:
    below = f"    <p>{{{{ {layout['subheading']} }}}}</p>\n" if "subheading" in layout else ""
    company, contact = _TENANT, ""
    if "company" in layout:
        # Never the name of today on an invoice that was issued under another one.
        company = (
            f"{{%- if doc.docstatus|default(1) == 0 %}}\n{_TENANT}{{%- else %}}\n"
            f"{_side(layout['company'], css='print-tenant')}{{%- endif %}}\n"
        )
        contact = (
            "{%- if doc.docstatus|default(1) != 0 %}\n"
            f"{_contact(layout['company'])}{{%- endif %}}\n"
        )
    return (
        _LETTERHEAD.replace("COMPANY", company)
        .replace("CONTACT", contact)
        .replace("SUBHEADING", below)
        .replace("HEADING", layout["heading"])
    )


def _parties(layout: Layout) -> str:
    """The other party on the left, the facts of the document on the right."""
    who = ""
    if "party" in layout:
        who = _side(layout["party"], css="print-name") + _contact(layout["party"])
    return (
        f'<div class="print-parties">\n<div class="print-half">\n{who}</div>\n'
        '<div class="print-half"><table class="print-facts"><tbody>\n'
        f"{_rows(layout['facts'])}</tbody></table></div>\n</div>\n"
    )


def _lines(table: Lines) -> str:
    """The child table, with a column for every field at least one line shows."""
    shown: list[str] = []
    head: list[str] = []
    cells: list[str] = []
    for item in table["columns"]:
        name = f"has_{item['field']}"
        condition = f"lines|selectattr('{item['field']}', 'defined')|list|length > 0"
        if item.get("kind") == "link":
            values = f"lines|map(attribute='{item['field']}', default='')"
            condition = f"{values}|select('in', titles)|list|length > 0"
        if "when" in item:
            condition = f"{item['when']} and {condition}"
        shown.append(f"{{%- set {name} = {condition} %}}\n")
        classes = ["print-value"] if item.get("kind") in _ON_THE_RIGHT else []
        css = f' class="{" ".join(classes)}"' if classes else ""
        if "unit" in item or item.get("kind") in _WRAPPED:
            classes.append("print-wrap")
        cell_css = f' class="{" ".join(classes)}"' if classes else ""
        head.append(f"{{%- if {name} %}}<th{css}>{{{{ {item['label']} }}}}</th>{{% endif %}}\n")
        value = _written(item, "line")
        if item.get("kind") != "tax_rate":
            value = f"{{% if {_has_value(item, 'line')} %}}{value}{{% endif %}}"
        if "unit" in item:
            unit = f"line.{item['unit']}"
            css = f'{{% if {unit}|length > {_LONG_UNIT} %}} class="print-long"{{% endif %}}'
            value += (
                f"{{% if {unit}|default('', true) %}}"
                f" <span{css}>{{{{ {unit} }}}}</span>{{% endif %}}"
            )
        cells.append(f"{{%- if {name} %}}<td{cell_css}>{value}</td>{{% endif %}}\n")
    title = f"<h2>{{{{ {table['title']} }}}}</h2>\n" if "title" in table else ""
    return (
        f"{{%- set lines = doc.{table['field']}|default([]) or [] %}}\n"
        f"{''.join(shown)}"
        f'{{%- if lines %}}\n{title}<table class="print-lines">\n'
        f"<thead><tr>\n{''.join(head)}</tr></thead>\n<tbody>\n"
        f"{{%- for line in lines %}}\n<tr>\n{''.join(cells)}</tr>\n{{%- endfor %}}\n"
        "</tbody></table>\n{%- endif %}\n"
    )


def _payment(payment: Payment) -> str:
    """Where to pay, in one piece; nothing when the document names no account."""
    some = " or ".join(_has_value(item, "doc") for item in payment["fields"])
    return (
        f"{{%- if ({payment['when']}) and ({some}) %}}\n"
        f'<div class="print-payment"><h2>{{{{ {payment["title"]} }}}}</h2>\n'
        f"{_labelled(payment['fields'])}</div>\n{{%- endif %}}\n"
    )


def _notes(notes: Field) -> str:
    """The notes, and the end of the ``print-end`` that short ones still belong to."""
    text = f"doc.{notes['field']}|default('', true)"
    shown = _only_with_a_value(
        notes,
        f'<h2>{{{{ {notes["label"]} }}}}</h2>\n<p class="print-notes">{_written(notes, "doc")}</p>',
    )
    return (
        f"{{%- set long_notes = {text}|length > {_LONG_NOTES}"
        f" or ({text}).splitlines()|length > {_MANY_LINES} %}}\n"
        f"{{%- if long_notes %}}</div>{{% endif %}}\n{shown}"
        "{%- if not long_notes %}</div>{% endif %}\n"
    )


def document_template(layout: Layout) -> str:
    """The Jinja template of a shipped format (see the module docstring)."""
    taxes = layout.get("taxes")
    parts = [_MONEY, _PERCENT]
    if taxes is not None:
        rows = f"doc.{taxes}|default([])|by_number('rate')"
        parts += [f"{{%- set taxes = {rows} -%}}\n", _TAX_RATE]
    accent = "{{ (theme.colors|default({})).primary|default('currentcolor') }}"
    parts += [
        f'<div class="print-document" style="--print-accent: {accent}">\n',
        _letterhead(layout),
        _parties(layout),
    ]
    if "lines" in layout:
        parts.append(_lines(layout["lines"]))
    totals = _rows(layout.get("totals", ()), last_is_sum=True) + _rows(
        layout.get("after_totals", ())
    )
    # On the last page the last line of the document comes along, so that what is
    # left over never stands there alone.
    parts.append('<div class="print-end">\n')
    if totals or taxes is not None:
        parts.append('<div class="print-sums">\n')
        if taxes is not None:
            parts.append(_TAXES)
        parts.append(f'<table class="print-totals"><tbody>\n{totals}</tbody></table>\n</div>\n')
    if "payment" in layout:
        parts.append(_payment(layout["payment"]))
    parts.append(_notes(layout["notes"]) if "notes" in layout else "</div>\n")
    parts.append("</div>\n")
    return "".join(parts)


def print_texts(entity_key: str, language: str | None) -> dict[str, Any]:
    """The texts a template may print, as ``texts``, in ``language``.

    The shared ones are ``printing.document.*`` of this module's catalog; the
    module of the document adds its own ``<module>.print.*``. ``texts.options``
    has the names of the choices of each select field. A text without a
    translation is English.
    """
    module = entity_key.partition(".")[0]
    own, fields = f"{module}.print.", f"{entity_key}.fields."
    texts: dict[str, Any] = {}
    options: dict[str, dict[str, str]] = {}
    for candidate in reversed(fallback_chain(language or DEFAULT_LANGUAGE)):
        for key, text in (load_module_catalog("printing", candidate) or {}).items():
            if key.startswith(_SHARED):
                texts[key.removeprefix(_SHARED)] = text
        for key, text in (load_module_catalog(module, candidate) or {}).items():
            if key.startswith(own):
                texts[key.removeprefix(own)] = text
            elif key.startswith(fields):
                field, found, choice = key.removeprefix(fields).partition(".options.")
                if found:
                    options.setdefault(field, {})[choice] = text
    return {**texts, "options": options}
