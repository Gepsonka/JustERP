export interface FieldDef {
  name: string;
  type: string;
  required?: boolean;
  label?: string;
}

export interface EntityMeta {
  entity: string;
  label: string;
  fields: FieldDef[];
}
