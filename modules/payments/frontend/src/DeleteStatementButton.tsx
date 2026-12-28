import { recordDocField, useI18n, useMayDelete, type RecordActionSlotProps } from "@justerp/engine";
import { Button } from "@justerp/ui";
import { Trash2 } from "lucide-react";
import { useState, type JSX } from "react";
import { useNavigate } from "react-router-dom";
import { deleteStatement, type StatementRef } from "./paymentsApi.js";
import { StatementQuestion } from "./StatementQuestion.js";

const STATEMENT = "payments.BankStatement";

/**
 * Deletes a bank statement with all of its lines, after a question (issue #590):
 * the way out for a file that went into the wrong bank account. Nothing without
 * the right to delete statements.
 */
export function DeleteStatementButton({
  statement,
  onDeleted,
}: {
  statement: StatementRef;
  onDeleted: () => void;
}): JSX.Element | null {
  const { t } = useI18n();
  const [asking, setAsking] = useState(false);
  if (!useMayDelete(STATEMENT)) return null;
  return (
    <>
      <Button type="button" variant="outline" size="sm" onClick={() => setAsking(true)}>
        <Trash2 aria-hidden className="size-4" />
        {t("payments.statement.delete")}
      </Button>
      {asking && (
        <StatementQuestion
          title={t("payments.statement.delete_title", { statement: statement.name })}
          description={t("payments.statement.delete_description")}
          confirm={t("payments.statement.delete")}
          onClose={() => setAsking(false)}
          onConfirm={async () => {
            await deleteStatement(statement);
            setAsking(false);
            onDeleted();
          }}
        />
      )}
    </>
  );
}

/** The same on the statement's own page, which has nothing to show afterwards. */
export function DeleteStatementAction({
  documentId,
  doc,
}: RecordActionSlotProps): JSX.Element | null {
  const navigate = useNavigate();
  const version = (doc as { version?: unknown } | null | undefined)?.version;
  if (typeof documentId !== "string" || typeof version !== "number") return null;
  return (
    <DeleteStatementButton
      statement={{ id: documentId, name: recordDocField(doc, "name") ?? "", version }}
      onDeleted={() => void navigate(`/app/${STATEMENT}`)}
    />
  );
}
