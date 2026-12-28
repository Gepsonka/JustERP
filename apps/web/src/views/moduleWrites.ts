/**
 * What widgets of a module wrote into other fields of a form, as far as a save
 * has to know it: a customer on an invoice brings the address along.
 *
 * - A field that a widget filled in, or was about to, and that is empty now was emptied by the
 *   person, so a save says so. Without this it would look untouched on a new
 *   document, and the server would fill it in again.
 * - A field whose value the widget does not know yet is left out of a save, so
 *   the server decides.
 */
export class ModuleWrites {
  readonly #filled = new Set<string>();
  readonly #unknown = new Set<string>();

  /** A widget wrote the field; `unknown` if the value is still to come. */
  written(field: string, value: unknown, unknown = false): void {
    if (unknown) this.#unknown.add(field);
    else this.#unknown.delete(field);
    if (value !== null && value !== undefined && value !== "") this.#filled.add(field);
  }

  /**
   * The person changed the field: from now on what the form shows counts, also
   * nothing, where a value was still to come.
   */
  edited(field: string): void {
    if (this.#unknown.delete(field)) this.#filled.add(field);
  }

  /** The form shows other values now, except in the fields of `keep`. */
  forget(keep: ReadonlySet<string> = new Set()): void {
    for (const fields of [this.#filled, this.#unknown]) {
      for (const field of fields) if (!keep.has(field)) fields.delete(field);
    }
  }

  isFilled(field: string): boolean {
    return this.#filled.has(field);
  }

  isUnknown(field: string): boolean {
    return this.#unknown.has(field);
  }
}
