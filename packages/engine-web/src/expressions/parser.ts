/**
 * Recursive-descent parser for the safe expression language (GRAMMAR.md §2).
 *
 * `parseExpression` turns source text into a closed AST of literals, paths,
 * whitelisted calls, and pure operators. Nesting (parens, lists, calls, `not`,
 * unary minus) is capped by `MAX_DEPTH`; oversized inputs fail with
 * `ExpressionSyntaxError` before any evaluation happens. Mirrors
 * `erp_core/expressions/parser.py` exactly.
 */

import { ExpressionSyntaxError } from "./errors.js";
import type { DecimalValue } from "./decimal.js";
import { tokenize, type Token, type TokenKind } from "./lexer.js";

export const MAX_EXPRESSION_LENGTH = 1000;
export const MAX_DEPTH = 20;
export const MAX_LIST_ITEMS = 100;

export type ComparisonOp = "==" | "!=" | "<" | "<=" | ">" | ">=";

export const FUNCTION_NAMES: ReadonlySet<string> = new Set([
  "len",
  "lower",
  "upper",
  "today",
  "date",
  "contains",
]);

export const KEYWORDS: ReadonlySet<string> = new Set([
  "and",
  "or",
  "not",
  "in",
  "true",
  "false",
  "null",
]);

export const ROOT_NAMES: ReadonlySet<string> = new Set(["doc", "user", "today"]);

export type ExpressionNode =
  | { kind: "literal"; value: string | DecimalValue | boolean | null; position: number }
  | { kind: "list"; items: ExpressionNode[]; position: number }
  | { kind: "path"; segments: string[]; position: number }
  | { kind: "call"; name: string; args: ExpressionNode[]; position: number }
  | { kind: "unary"; op: "-" | "not"; operand: ExpressionNode; position: number }
  | {
      kind: "binary";
      op: "and" | "or";
      left: ExpressionNode;
      right: ExpressionNode;
      position: number;
    }
  | {
      kind: "compare";
      op: ComparisonOp;
      left: ExpressionNode;
      right: ExpressionNode;
      position: number;
    }
  | { kind: "in"; left: ExpressionNode; right: ExpressionNode; position: number };

const COMPARISON_OPS: ReadonlySet<string> = new Set(["==", "!=", "<", "<=", ">", ">="]);

export function parseExpression(expression: string): ExpressionNode {
  if (expression.length > MAX_EXPRESSION_LENGTH) {
    throw new ExpressionSyntaxError(
      `expression is ${expression.length} characters; the maximum is ${MAX_EXPRESSION_LENGTH}`,
      { position: 0 },
    );
  }
  const parser = new Parser(tokenize(expression));
  const node = parser.parseExpression(0);
  const extra = parser.peek();
  if (extra.kind !== "eof") {
    throw new ExpressionSyntaxError(
      `unexpected '${extra.text}' at offset ${extra.position}; expected the end of the expression`,
      { position: extra.position },
    );
  }
  return node;
}

class Parser {
  private index = 0;

  constructor(private readonly tokens: Token[]) {}

  parseExpression(depth: number): ExpressionNode {
    return this.parseOr(depth);
  }

  peek(): Token {
    const token = this.tokens[this.index];
    if (token === undefined) {
      throw new Error("parser ran past the end of the token list");
    }
    return token;
  }

  private next(): Token {
    const token = this.peek();
    this.index += 1;
    return token;
  }

  private expect(kind: TokenKind, what: string): Token {
    const token = this.next();
    if (token.kind !== kind) {
      throw new ExpressionSyntaxError(
        `expected ${what} at offset ${token.position}, found '${token.text}'`,
        { position: token.position },
      );
    }
    return token;
  }

  private parseOr(depth: number): ExpressionNode {
    let node = this.parseAnd(depth);
    while (this.peek().kind === "name" && this.peek().text === "or") {
      const op = this.next();
      node = {
        kind: "binary",
        op: "or",
        left: node,
        right: this.parseAnd(depth),
        position: op.position,
      };
    }
    return node;
  }

  private parseAnd(depth: number): ExpressionNode {
    let node = this.parseNot(depth);
    while (this.peek().kind === "name" && this.peek().text === "and") {
      const op = this.next();
      node = {
        kind: "binary",
        op: "and",
        left: node,
        right: this.parseNot(depth),
        position: op.position,
      };
    }
    return node;
  }

  private parseNot(depth: number): ExpressionNode {
    const token = this.peek();
    if (token.kind === "name" && token.text === "not") {
      this.next();
      checkDepth(token.position, depth);
      return {
        kind: "unary",
        op: "not",
        operand: this.parseNot(depth + 1),
        position: token.position,
      };
    }
    return this.parseCmpOrIn(depth);
  }

  /**
   * One comparison level: a single `in` or comparison op at most. Chained
   * operators (`1 < 2 < 3`, `1 in [1] == true`) leave the second operator
   * unconsumed, so `parseExpression` rejects them as trailing input.
   */
  private parseCmpOrIn(depth: number): ExpressionNode {
    const left = this.parseUnary(depth);
    const token = this.peek();
    if (token.kind === "name" && token.text === "in") {
      this.next();
      return { kind: "in", left, right: this.parseUnary(depth), position: token.position };
    }
    if (token.kind === "op") {
      if (!COMPARISON_OPS.has(token.text)) {
        throw new ExpressionSyntaxError(
          `unsupported operator '${token.text}' at offset ${token.position}`,
          { position: token.position },
        );
      }
      this.next();
      return {
        kind: "compare",
        op: token.text as ComparisonOp,
        left,
        right: this.parseUnary(depth),
        position: token.position,
      };
    }
    return left;
  }

  private parseUnary(depth: number): ExpressionNode {
    const token = this.peek();
    if (token.kind === "minus") {
      this.next();
      checkDepth(token.position, depth);
      return {
        kind: "unary",
        op: "-",
        operand: this.parseUnary(depth + 1),
        position: token.position,
      };
    }
    return this.parsePrimary(depth);
  }

  private parsePrimary(depth: number): ExpressionNode {
    const token = this.peek();
    if (token.kind === "lparen") {
      this.next();
      checkDepth(token.position, depth);
      const node = this.parseOr(depth + 1);
      this.expect("rparen", "')'");
      return node;
    }
    if (token.kind === "lbracket") {
      return this.parseList(depth);
    }
    if (token.kind === "string") {
      this.next();
      if (typeof token.value !== "string") {
        throw new Error("string token without a decoded value");
      }
      return { kind: "literal", value: token.value, position: token.position };
    }
    if (token.kind === "number") {
      this.next();
      if (token.value === null || typeof token.value === "string") {
        throw new Error("number token without a decimal value");
      }
      return { kind: "literal", value: token.value, position: token.position };
    }
    if (token.kind === "name") {
      return this.parseNameOrCall(depth);
    }
    throw new ExpressionSyntaxError(
      `unexpected '${token.text}' at offset ${token.position}; expected a value, name, or '('`,
      { position: token.position },
    );
  }

  private parseNameOrCall(depth: number): ExpressionNode {
    const token = this.next();
    if (token.text === "true" || token.text === "false" || token.text === "null") {
      if (this.peek().kind === "lparen") {
        throw new ExpressionSyntaxError(
          `unexpected '(' at offset ${this.peek().position}; '${token.text}' is a literal, not a function`,
          { position: this.peek().position },
        );
      }
      const value = token.text === "true" ? true : token.text === "false" ? false : null;
      return { kind: "literal", value, position: token.position };
    }
    if (
      token.text === "and" ||
      token.text === "or" ||
      token.text === "not" ||
      token.text === "in"
    ) {
      throw new ExpressionSyntaxError(
        `unexpected keyword '${token.text}' at offset ${token.position}`,
        {
          position: token.position,
        },
      );
    }
    if (token.text.startsWith("_")) {
      throw new ExpressionSyntaxError(
        `private name '${token.text}' is not allowed at offset ${token.position}`,
        { position: token.position },
      );
    }
    if (this.peek().kind === "lparen") {
      return this.parseCall(token.text, token.position, depth);
    }
    return this.parsePath(token.text, token.position);
  }

  private parseCall(name: string, position: number, depth: number): ExpressionNode {
    this.next(); // consume '('
    checkDepth(position, depth);
    const args: ExpressionNode[] = [];
    if (this.peek().kind !== "rparen") {
      args.push(this.parseOr(depth + 1));
      while (this.peek().kind === "comma") {
        this.next();
        args.push(this.parseOr(depth + 1));
      }
    }
    this.expect("rparen", "')' or ','");
    return { kind: "call", name, args, position };
  }

  private parseList(depth: number): ExpressionNode {
    const bracket = this.next();
    checkDepth(bracket.position, depth);
    const items: ExpressionNode[] = [];
    if (this.peek().kind !== "rbracket") {
      items.push(this.parseOr(depth + 1));
      while (this.peek().kind === "comma") {
        this.next();
        items.push(this.parseOr(depth + 1));
      }
    }
    this.expect("rbracket", "']' or ','");
    if (items.length > MAX_LIST_ITEMS) {
      throw new ExpressionSyntaxError(
        `list has ${items.length} items; the maximum is ${MAX_LIST_ITEMS}`,
        { position: bracket.position },
      );
    }
    return { kind: "list", items, position: bracket.position };
  }

  private parsePath(first: string, position: number): ExpressionNode {
    const segments = [first];
    while (this.peek().kind === "dot") {
      this.next();
      segments.push(this.expect("name", "a field name after '.'").text);
    }
    for (const name of segments) {
      if (name.startsWith("_")) {
        throw new ExpressionSyntaxError(
          `private access '${name}' is not allowed at offset ${position}`,
          { position },
        );
      }
      if (KEYWORDS.has(name)) {
        throw new ExpressionSyntaxError(
          `keyword '${name}' cannot be a field name (offset ${position})`,
          { position },
        );
      }
    }
    return { kind: "path", segments, position };
  }
}

function checkDepth(position: number, depth: number): void {
  if (depth >= MAX_DEPTH) {
    throw new ExpressionSyntaxError(
      `expression nesting exceeds the maximum depth of ${MAX_DEPTH}`,
      { position },
    );
  }
}
