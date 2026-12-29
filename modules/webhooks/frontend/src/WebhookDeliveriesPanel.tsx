import { formatDateTime, parseMoment, useI18n, type SlotProps } from "@justerp/engine";
import {
  Button,
  Card,
  CardContent,
  CardHeader,
  CardTitle,
  StatusBadge,
  type StatusTone,
} from "@justerp/ui";
import { Copy, FlaskConical, KeyRound, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useState, type JSX } from "react";
import { KeyNotice, type KeyProblem } from "./KeyNotice.js";
import {
  fetchDeliveries,
  redeliver,
  rotateSecret,
  sendTestEvent,
  type DeliveryEntry,
} from "./webhookApi.js";

const STATUS_TONE: Record<DeliveryEntry["status"], StatusTone> = {
  succeeded: "success",
  pending: "info",
  failed: "warning",
  dead: "danger",
};

function formatWhen(iso: string, language: string): string {
  return parseMoment(iso) === null ? iso : formatDateTime(iso, language);
}

/**
 * Delivery log panel for the `webhooks.WebhookSubscription.form.footer` slot
 * (issue #55). Lists recent deliveries with status, attempts and response
 * code; offers "Send test event" and per-row "Redeliver". Renders nothing
 * for other entities or unsaved documents, so the generic form stays
 * untouched. Secrets never appear here: rotation shows the new secret
 * once with a copy button.
 */
export function WebhookDeliveriesPanel(props: SlotProps): JSX.Element | null {
  const entity = props.entity;
  const documentId = props.documentId;
  if (entity !== "webhooks.WebhookSubscription" || typeof documentId !== "string") {
    return null;
  }
  // A separate component so its hooks never run behind the early return above.
  return <SubscriptionDeliveries subscriptionId={documentId} />;
}

/** Says why there is nothing to send again. */
function RemovedContent(): JSX.Element {
  const { t } = useI18n();
  return <span className="w-full text-xs text-muted-foreground">{t("copies.removed")}</span>;
}

function SubscriptionDeliveries({ subscriptionId }: { subscriptionId: string }): JSX.Element {
  const { language } = useI18n();
  const [deliveries, setDeliveries] = useState<DeliveryEntry[] | null>(null);
  const [secretConfigured, setSecretConfigured] = useState(false);
  const [keyProblem, setKeyProblem] = useState<KeyProblem | null>(null);
  const serverHasKey = keyProblem === null || keyProblem === "secret_unreadable";
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [shownSecret, setShownSecret] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  const reload = useCallback(async () => {
    try {
      const result = await fetchDeliveries(subscriptionId);
      setDeliveries(result.deliveries);
      setSecretConfigured(result.secretConfigured);
      setKeyProblem(result.keyProblem);
      setError(null);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Load failed.");
    }
  }, [subscriptionId]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- pre-existing state sync from loaded data; deriving it during render changes when the draft resets
    setDeliveries(null);
    setShownSecret(null);
    void reload();
  }, [reload]);

  async function run(action: () => Promise<unknown>): Promise<void> {
    setBusy(true);
    setError(null);
    try {
      await action();
      await reload();
    } catch (caught) {
      await reload(); // what was refused may have changed; the reason below stays
      setError(caught instanceof Error ? caught.message : "Action failed.");
    } finally {
      setBusy(false);
    }
  }

  async function onRotate(): Promise<void> {
    setBusy(true);
    setError(null);
    setCopied(false);
    try {
      const secret = await rotateSecret(subscriptionId);
      setShownSecret(secret);
      await reload();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Rotation failed.");
    } finally {
      setBusy(false);
    }
  }

  async function onCopy(): Promise<void> {
    if (shownSecret === null) return;
    try {
      await navigator.clipboard.writeText(shownSecret);
      setCopied(true);
    } catch {
      setError("Copy failed: select the secret and copy it manually.");
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-[15px]">Webhook deliveries</CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={busy || keyProblem !== null}
            onClick={() => void run(() => sendTestEvent(subscriptionId))}
          >
            <FlaskConical className="size-4" aria-hidden="true" />
            Send test event
          </Button>
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={busy || !serverHasKey}
            onClick={() => void onRotate()}
          >
            <KeyRound className="size-4" aria-hidden="true" />
            {secretConfigured ? "Rotate secret" : "Provision secret"}
          </Button>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            disabled={busy}
            onClick={() => void run(() => reload())}
            aria-label="Reload deliveries"
          >
            <RefreshCw className="size-4" aria-hidden="true" />
          </Button>
          {!secretConfigured && serverHasKey && (
            <span className="text-sm text-muted-foreground">
              No signing secret yet: provision one before deliveries can succeed.
            </span>
          )}
        </div>
        {/* Also by the event types, but those fill a screen of their own. */}
        {keyProblem !== null && <KeyNotice problem={keyProblem} />}
        {shownSecret !== null && (
          <div
            role="alert"
            className="rounded-md border border-border bg-warning-soft p-3 text-warning-soft-foreground"
          >
            <p className="text-sm font-medium">
              Copy this secret now: it is shown once and never again.
            </p>
            <div className="mt-2 flex items-center gap-2">
              <code className="min-w-0 flex-1 break-all rounded bg-muted px-2 py-1 font-mono text-xs">
                {shownSecret}
              </code>
              <Button type="button" variant="outline" size="sm" onClick={() => void onCopy()}>
                <Copy className="size-4" aria-hidden="true" />
                {copied ? "Copied" : "Copy"}
              </Button>
            </div>
          </div>
        )}
        {error !== null && (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        )}
        {deliveries === null ? (
          <p className="text-sm text-muted-foreground">Loading deliveries…</p>
        ) : deliveries.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            No deliveries yet. Send a test event to verify the receiver.
          </p>
        ) : (
          <ul className="flex flex-col gap-2">
            {deliveries.map((delivery) => (
              <li
                key={delivery.delivery_id}
                className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-md border border-border px-3 py-2 text-sm"
              >
                <StatusBadge tone={STATUS_TONE[delivery.status]}>{delivery.status}</StatusBadge>
                <code className="font-mono text-xs text-muted-foreground">
                  {delivery.event_type}
                </code>
                <span className="text-xs text-muted-foreground">
                  {delivery.attempts} attempt{delivery.attempts === 1 ? "" : "s"}
                  {delivery.last_status_code !== null && ` · HTTP ${delivery.last_status_code}`}
                  {" · "}
                  {formatWhen(delivery.created_at, language)}
                </span>
                {delivery.last_error !== null && delivery.last_error.length > 0 && (
                  <span
                    className="w-full truncate text-xs text-destructive"
                    title={delivery.last_error}
                  >
                    {delivery.last_error}
                  </span>
                )}
                {delivery.emptied_at !== null && <RemovedContent />}
                {delivery.emptied_at === null &&
                  (delivery.status === "failed" || delivery.status === "dead") && (
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      disabled={busy}
                      onClick={() => void run(() => redeliver(delivery.delivery_id))}
                      className="ms-auto"
                    >
                      Redeliver
                    </Button>
                  )}
              </li>
            ))}
          </ul>
        )}
      </CardContent>
    </Card>
  );
}
