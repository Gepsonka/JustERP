# Expression Language v1 — Grammar and Semantics

Safe expression language for `depends_on`, workflow transition conditions, and
automation rules (`ARCHITECTURE.md` §16, §17.2, §23). Parsed by small
hand-written recursive-descent parsers — never `eval`'d:

- Python: `packages/erp-core/src/erp_core/expressions/`
- TypeScript: `packages/engine-web/src/expressions/`

Both implementations pass the shared conformance vectors in
`schemas/expressions/vectors.json`. When this document and an implementation
disagree, this document wins; fix the implementation and add a vector.

## 1. Design goals

- **Safe:** no attribute access beyond plain data keys, no assignment, no loops,
  no string escapes into code, no prototype access in TypeScript. Unknown names
  and type errors fail closed with a typed error, never with an exception leak.
- **Deterministic:** the same expression, context, and `today` give the same
  result in Python and TypeScript, including edge cases (missing fields,
  `null`, decimal scales, non-ASCII strings).
- **Small:** workflow conditions and show/hide rules only. Anything bigger
  belongs in a controller, hook, or (later) automation action.

## 2. EBNF grammar

```ebnf
expr        = or_expr ;
or_expr     = and_expr , { "or" , and_expr } ;
and_expr    = not_expr , { "and" , not_expr } ;
not_expr    = "not" , not_expr | in_expr ;
in_expr     = cmp_expr , [ "in" , cmp_expr ] ;
cmp_expr    = unary , [ comp_op , unary ] ;
comp_op     = "==" | "!=" | "<" | "<=" | ">" | ">=" ;
unary       = "-" , unary | primary ;
primary     = literal | list | call | path | "(" , expr , ")" ;
list        = "[" , [ expr , { "," , expr } ] , "]" ;
call        = func_name , "(" , [ expr , { "," , expr } ] , ")" ;
path        = name , { "." , name } ;
func_name   = "len" | "lower" | "upper" | "today" | "date" | "contains" ;
literal     = string | number | "true" | "false" | "null" ;
name        = letter , { letter | digit | "_" } ;   (* segments starting with "_" rejected, §5 *)
string      = "'" , { char | escape } , "'" | '"' , { char | escape } , '"' ;
escape      = "\\" | "\'" | '\"' | "\n" | "\t" | "\r" ;
number      = digits , [ "." , digits ] , [ exponent ] ;
digits      = digit , { digit } ;
exponent    = ( "e" | "E" ) , [ "+" | "-" ] , digits ;
```

Notes:

- Keywords (`and`, `or`, `not`, `in`, `true`, `false`, `null`) are lowercase and
  reserved: they cannot be used as path segments or function names.
- Comparison and `in` do **not** chain and do not mix at one level:
  `1 < 2 < 3` and `1 in [1] == true` are syntax errors. Each nesting level
  (expression, parenthesized group, list item, call argument) holds at most
  one `in` or comparison operator.
- `not a in b` parses as `not (a in b)`.
- Unary `-` applies to any unary expression (`-5`, `- doc.qty`, `--5`).
- There is no date literal syntax; build dates with `date("2026-01-01")`.
- There is no subscript syntax (`doc.items[0]` is a syntax error). Reach
  line items with `len(doc.items)` and `contains(doc.items, ...)`.

## 3. Evaluation context

The evaluator receives a context object with exactly three roots:

| Root    | Shape                                   | Example                                      |
| ------- | --------------------------------------- | -------------------------------------------- |
| `doc`   | record of the current document's fields | `{"status": "To Bill", "grand_total": 1200}` |
| `user`  | record of the current user              | `{"id": "u-1", "roles": ["Sales User"]}`     |
| `today` | the business date (ISO `YYYY-MM-DD`)    | `"2026-10-30"` (injected by the caller; §7)  |

`today` may be referenced bare (`date("2026-01-01") <= today`) or called as
`today()` with no arguments; both yield the same date value. It is the day in the
time zone of the person, else of their company, on the server and on the web
(issue #538).

## 4. Value model

| Type    | Python                  | TypeScript                                          |
| ------- | ----------------------- | --------------------------------------------------- |
| null    | `None`                  | `{ kind: "null" }`                                  |
| boolean | `bool`                  | `{ kind: "boolean"; value: boolean }`               |
| decimal | `Decimal` (exact)       | `{ kind: "decimal"; text: string }` normalized (§8) |
| string  | `str` (code points)     | `{ kind: "string"; value: string }`                 |
| date    | `datetime.date`         | `{ kind: "date"; iso: string }` (`YYYY-MM-DD`)      |
| list    | `list` of values        | `{ kind: "list"; items: ExprValue[] }`              |
| record  | `dict` (traversal only) | internal map (traversal only, §5)                   |

Context input is plain JSON-like data. JSON numbers become decimals
(Python: `json` with `parse_float=Decimal`, `parse_int=Decimal`; TypeScript:
`String(n)` — therefore **context numbers in `vectors.json` must be exactly
representable as IEEE-754 doubles**; larger magnitudes are exercised through
expression literals, which both lexers read exactly). JSON strings stay
strings — they are never coerced to numbers or dates.

## 5. Member access

- Paths start at `doc`, `user`, or `today`. Any other root name is an
  `ExpressionEvalError` (unknown name).
- Every name — path segments and called function names alike — must match
  `name` and **must not start with `_`**. A name starting with `_`
  (including `__...__`) is an `ExpressionSyntaxError`, so dunder and private
  members are unreachable in both languages.
  Lookups use own-key access only (`dict.get` in Python, own-property checks
  in TypeScript), so `constructor`/`prototype` never resolve even if present.
- A missing key, or traversal through `null`/a scalar, yields `null`
  (never an error): `doc.missing` is `null`, and so is `doc.missing.deeper`.
- Records are traversal-only: comparing them (`==`, `<`, ...) with anything
  is `false` (`!=` is `true`); ordering on records is `false`.

## 6. Operators

### 6.1 `==` / `!=`

- `null == null` is `true`; `null` compared with anything else is `false`
  (`!=` is `true`).
- Otherwise both sides must have the **same type**; mismatched types compare
  `false` (`!=` is `true`). In particular `true == 1` is `false` (booleans
  only equal booleans) and `"1" == 1` is `false` (no string/number coercion).
- Same-type comparison: booleans by value; decimals by exact numeric value
  (`1.0 == 1.00` is `true`); strings by Unicode code points, case-sensitive;
  dates chronologically; lists element-wise with equal length (elements use
  these same rules); records are never equal (see §5).

### 6.2 `<` / `<=` / `>` / `>=`

Defined for decimals (exact numeric order), strings (code-point order,
case-sensitive), and dates (chronological order). **Everything else is
`false`**: `null`, booleans, lists, records, and mismatched types on either
side. Ordering never raises.

### 6.3 `in`

`x in list` tests membership with `==` semantics (§6.1), so
`null in [null]` is `true`. The right-hand side must evaluate to a list,
otherwise `ExpressionEvalError`. `x in []` is `false`.

### 6.4 `and` / `or` / `not`

Operands use truthiness (§9) and the result is always a boolean.
`and`/`or` short-circuit left to right (so `false and <error>` is `false`).

## 7. Functions (whitelist)

Only these functions exist. Anything else is an `ExpressionEvalError`
(unknown function). Wrong argument counts are `ExpressionEvalError`.

| Function                | Result                                                                                                                             |
| ----------------------- | ---------------------------------------------------------------------------------------------------------------------------------- |
| `len(x)`                | chars (code points) for strings, items for lists, `0` for `null`; else error                                                       |
| `lower(s)` / `upper(s)` | case-mapped string; `null` maps to `null`; else error                                                                              |
| `today()`               | the context `today` as a date (no arguments)                                                                                       |
| `date(x)`               | parses strict `YYYY-MM-DD` strings to dates; a date is returned unchanged; else error                                              |
| `contains(hay, needle)` | substring test for strings, membership test for lists; `null` haystack is `false`; `null` needle against a string is `false` (§10) |

`date()` accepts only the strict extended format with a valid calendar day
(`2026-02-29` is an error; leap days like `2024-02-29` are fine).

## 8. Numbers

Literals are arbitrary-precision decimals: optional fraction, optional
`e`/`E` exponent (`1e3`, `2.5E-2`). Python compares with `Decimal` exactly.
TypeScript normalizes to `(sign, intDigits, fracDigits)` with leading/trailing
zeros stripped (zero of any scale, including `-0.00`, normalizes to one
canonical zero) and compares digit strings — no floating point anywhere.
`1.0 == 1.00`, `1e3 == 1000`, and `0.1 + 0.2`-style inputs (written as
literals) compare exactly in both implementations.

## 9. Truthiness

Used by `and`/`or`/`not` and by hosts (`depends_on` visibility, workflow
`condition` gating):

| Value   | Truthy when ...      |
| ------- | -------------------- |
| `null`  | never                |
| boolean | its value            |
| decimal | non-zero (any scale) |
| string  | non-empty            |
| date    | always               |
| list    | non-empty            |
| record  | always               |

## 10. `null` summary

Missing fields are `null` and `null` propagates gently:

- `doc.missing` → `null`; `doc.missing.deep` → `null`.
- `null == null` → `true`; `null` vs anything else → `==` is `false`.
- Ordering with `null` → `false`. `null in [..]` follows membership.
- `not null` → `true`. `len(null)` → `0`. `lower(null)`/`upper(null)` → `null`.
- `contains(null, x)` → `false`; `contains(str, null)` → `false`.
- Calling `date(null)` or arithmetic-free misuse like `len(1)` raises
  `ExpressionEvalError`.

## 11. Limits and errors

| Limit                                       | Value      | Breach                  |
| ------------------------------------------- | ---------- | ----------------------- |
| `MAX_EXPRESSION_LENGTH`                     | 1000 chars | `ExpressionSyntaxError` |
| `MAX_DEPTH` (paren/call/`not`/list nesting) | 20         | `ExpressionSyntaxError` |
| `MAX_LIST_ITEMS`                            | 100 items  | `ExpressionSyntaxError` |

- `ExpressionSyntaxError` carries the character offset (`position`) where
  lexing/parsing failed (`len(expression)` for unexpected end of input,
  `0` for an over-length expression).
- `ExpressionEvalError` carries the offset of the offending node where known.
- Both subclass the engine's `ValidationError`, so the API maps them to
  HTTP 400 with the existing problem-details shape.

## 12. Security properties (why this is safe to run on user input)

- The lexer accepts a fixed token set; anything else (e.g. `@`, `$`, `;`,
  backticks, `[`...`]` subscripts) is a syntax error at that offset.
- The parser builds a closed AST: literals, paths, calls to six whitelisted
  functions, and pure operators. There is no assignment, lambda, attribute
  call (`doc.status.upper()` is a syntax error — calls take a bare
  whitelisted name), or import.
- The evaluator resolves paths against caller-supplied plain data with
  own-key lookups only; segments starting with `_` never parse, so dunder
  and private members are unreachable in both languages.
- Evaluation is total and side-effect free (no I/O, no clock reads except
  the injected `today` fallback, no recursion beyond `MAX_DEPTH`).
