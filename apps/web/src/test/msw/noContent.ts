import { HttpResponse } from "msw";

/** A 204 as the API sends it: FastAPI names JSON as its type, though it has no body. */
export function noContent(): HttpResponse<null> {
  return new HttpResponse(null, {
    status: 204,
    headers: { "content-type": "application/json" },
  });
}
