/** Typed errors for the safe expression language (`schemas/expressions/GRAMMAR.md`). */

export class ExpressionError extends Error {
  readonly position: number | null;

  constructor(message: string, options: { position: number | null }) {
    super(message);
    this.name = new.target.name;
    this.position = options.position;
  }
}

export class ExpressionSyntaxError extends ExpressionError {}

export class ExpressionEvalError extends ExpressionError {}
