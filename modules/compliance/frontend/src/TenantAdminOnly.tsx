import { ApiError } from "@justerp/engine";
import { useEffect, useState, type JSX, type ReactNode } from "react";
import { createComplianceClient } from "./complianceApi.js";

/**
 * Every compliance route is for Tenant Admins. Whoever else types a page's
 * address sees the server's refusal and nothing that looks usable.
 */
export function TenantAdminOnly({ children }: { children: ReactNode }): JSX.Element | null {
  const [answer, setAnswer] = useState<{ refusal: string | null } | null>(null);

  useEffect(() => {
    let current = true;
    void createComplianceClient()
      .listExports()
      .then(
        () => null,
        // Any other failure is for the page to report when it asks itself.
        (caught: unknown) =>
          caught instanceof ApiError && caught.status === 403 ? caught.message : null,
      )
      .then((refusal) => {
        if (current) setAnswer({ refusal });
      });
    return () => {
      current = false;
    };
  }, []);

  if (answer === null) return null;
  if (answer.refusal === null) return <>{children}</>;
  return (
    <p role="alert" className="text-sm text-destructive">
      {answer.refusal}
    </p>
  );
}
