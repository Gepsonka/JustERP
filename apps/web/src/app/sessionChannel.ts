/**
 * Tells the app's other tabs about a sign-in or sign-out. They share the
 * session cookie but each keeps its own records in memory, which would stay
 * on screen, and be there for whoever signs in next, until they notice.
 */
export type SessionEvent = { type: "signed-out" } | { type: "signed-in"; userId: string };

const CHANNEL = "justerp-session";

function isSessionEvent(data: unknown): data is SessionEvent {
  if (typeof data !== "object" || data === null || !("type" in data)) return false;
  if (data.type === "signed-out") return true;
  return data.type === "signed-in" && "userId" in data && typeof data.userId === "string";
}

export function announceSession(event: SessionEvent): void {
  if (typeof BroadcastChannel === "undefined") return;
  const channel = new BroadcastChannel(CHANNEL);
  channel.postMessage(event);
  channel.close();
}

/** Listen to the other tabs; returns the function that stops it. */
export function onSessionEvent(listener: (event: SessionEvent) => void): () => void {
  if (typeof BroadcastChannel === "undefined") return () => undefined;
  const channel = new BroadcastChannel(CHANNEL);
  channel.onmessage = (event: MessageEvent<unknown>) => {
    if (isSessionEvent(event.data)) listener(event.data);
  };
  return () => channel.close();
}
