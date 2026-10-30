/**
 * Lexer for the safe expression language (`schemas/expressions/GRAMMAR.md` §2).
 *
 * Produces a flat token list; the parser (`parser.ts`) builds the AST. Anything
 * outside the fixed token set (`@`, `$`, `;`, backticks, ...) fails here with
 * an `ExpressionSyntaxError` at the offending offset, so untrusted input never
 * reaches evaluation. Mirrors `erp_core/expressions/lexer.py` exactly.
 */

import { parseDecimal, type DecimalValue } from "./decimal.js";
import { ExpressionSyntaxError } from "./errors.js";

export type TokenKind =
  | "string"
  | "number"
  | "name"
  | "op"
  | "lparen"
  | "rparen"
  | "lbracket"
  | "rbracket"
  | "comma"
  | "dot"
  | "minus"
  | "eof";

export interface Token {
  readonly kind: TokenKind;
  readonly text: string;
  readonly value: string | DecimalValue | null;
  readonly position: number;
}

const COMPARISON_OPS: ReadonlySet<string> = new Set(["==", "!=", "<", "<=", ">", ">="]);

const ESCAPES: Readonly<Record<string, string>> = {
  "\\": "\\",
  "'": "'",
  '"': '"',
  n: "\n",
  t: "\t",
  r: "\r",
};

function isDigit(char: string): boolean {
  return char >= "0" && char <= "9";
}

function isNameStart(char: string): boolean {
  return (char >= "a" && char <= "z") || (char >= "A" && char <= "Z") || char === "_";
}

function isNameChar(char: string): boolean {
  return isNameStart(char) || isDigit(char);
}

/** Character at `index`, or `""` past the end (callers bounds-check first). */
function charAt(expression: string, index: number): string {
  return index < expression.length ? (expression[index] as string) : "";
}

export function tokenize(expression: string): Token[] {
  const tokens: Token[] = [];
  let index = 0;
  while (index < expression.length) {
    const char = charAt(expression, index);
    const start = index;
    if (char === " " || char === "\t" || char === "\n" || char === "\r") {
      index += 1;
    } else if (char === "(") {
      tokens.push({ kind: "lparen", text: char, value: null, position: start });
      index += 1;
    } else if (char === ")") {
      tokens.push({ kind: "rparen", text: char, value: null, position: start });
      index += 1;
    } else if (char === "[") {
      tokens.push({ kind: "lbracket", text: char, value: null, position: start });
      index += 1;
    } else if (char === "]") {
      tokens.push({ kind: "rbracket", text: char, value: null, position: start });
      index += 1;
    } else if (char === ",") {
      tokens.push({ kind: "comma", text: char, value: null, position: start });
      index += 1;
    } else if (char === ".") {
      tokens.push({ kind: "dot", text: char, value: null, position: start });
      index += 1;
    } else if (char === "-") {
      tokens.push({ kind: "minus", text: char, value: null, position: start });
      index += 1;
    } else if (char === "'" || char === '"') {
      const [text, value, next] = readString(expression, start);
      tokens.push({ kind: "string", text, value, position: start });
      index = next;
    } else if (isDigit(char)) {
      const [text, next] = readNumber(expression, start);
      tokens.push({ kind: "number", text, value: readDecimal(text, start), position: start });
      index = next;
    } else if (isNameStart(char)) {
      const [text, next] = readName(expression, start);
      tokens.push({ kind: "name", text, value: null, position: start });
      index = next;
    } else if (char === "=" || char === "!" || char === "<" || char === ">") {
      const [text, next] = readOp(expression, start);
      tokens.push({ kind: "op", text, value: null, position: start });
      index = next;
    } else {
      throw new ExpressionSyntaxError(`unexpected character '${char}' at offset ${start}`, {
        position: start,
      });
    }
  }
  tokens.push({ kind: "eof", text: "", value: null, position: expression.length });
  return tokens;
}

function readString(expression: string, start: number): [string, string, number] {
  const quote = charAt(expression, start);
  let out = "";
  let index = start + 1;
  while (index < expression.length) {
    const char = charAt(expression, index);
    if (char === quote) {
      return [expression.slice(start, index + 1), out, index + 1];
    }
    if (char === "\\") {
      const backslash = index;
      index += 1;
      if (index >= expression.length) {
        break;
      }
      const escaped = charAt(expression, index);
      const decoded = ESCAPES[escaped];
      if (decoded === undefined) {
        throw new ExpressionSyntaxError(`unknown escape '\\${escaped}' at offset ${backslash}`, {
          position: backslash,
        });
      }
      out += decoded;
      index += 1;
    } else {
      out += char;
      index += 1;
    }
  }
  throw new ExpressionSyntaxError(`unterminated string starting at offset ${start}`, {
    position: start,
  });
}

function readNumber(expression: string, start: number): [string, number] {
  let index = start;
  while (index < expression.length && isDigit(charAt(expression, index))) {
    index += 1;
  }
  if (charAt(expression, index) === ".") {
    index += 1;
    while (index < expression.length && isDigit(charAt(expression, index))) {
      index += 1;
    }
  }
  const marker = charAt(expression, index);
  if (marker === "e" || marker === "E") {
    let lookahead = index + 1;
    const sign = charAt(expression, lookahead);
    if (sign === "+" || sign === "-") {
      lookahead += 1;
    }
    if (lookahead < expression.length && isDigit(charAt(expression, lookahead))) {
      index = lookahead + 1;
      while (index < expression.length && isDigit(charAt(expression, index))) {
        index += 1;
      }
    }
  }
  return [expression.slice(start, index), index];
}

function readName(expression: string, start: number): [string, number] {
  let index = start;
  while (index < expression.length && isNameChar(charAt(expression, index))) {
    index += 1;
  }
  return [expression.slice(start, index), index];
}

function readOp(expression: string, start: number): [string, number] {
  const two = expression.slice(start, start + 2);
  if (COMPARISON_OPS.has(two)) {
    return [two, start + 2];
  }
  const char = charAt(expression, start);
  if (char === "<" || char === ">") {
    return [char, start + 1];
  }
  throw new ExpressionSyntaxError(
    `unexpected operator '${char}' at offset ${start} (did you mean '=='?)`,
    { position: start },
  );
}

function readDecimal(text: string, position: number): DecimalValue {
  try {
    return parseDecimal(text);
  } catch {
    throw new ExpressionSyntaxError(`invalid number '${text}' at offset ${position}`, {
      position,
    });
  }
}
