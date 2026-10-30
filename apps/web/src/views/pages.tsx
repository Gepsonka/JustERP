import type { JSX } from "react";
import { useParams } from "react-router-dom";
import { FormView } from "./FormView.js";
import { ListView } from "./ListView.js";

export function ListPage(): JSX.Element {
  const { entity } = useParams();
  if (entity === undefined || entity === "") {
    return <p role="alert">Missing entity in the URL.</p>;
  }
  return <ListView key={entity} entity={entity} />;
}

export function FormPage(): JSX.Element {
  const { entity, id } = useParams();
  if (entity === undefined || entity === "") {
    return <p role="alert">Missing entity in the URL.</p>;
  }
  if (id === undefined || id === "" || id === "new") {
    return <FormView entity={entity} documentId={null} />;
  }
  return <FormView entity={entity} documentId={id} />;
}
