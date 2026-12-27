/**
 * The session of this tab: an access token from the auth sidecar plus the
 * caller's tenant and roles, mirrored into the engine's session store.
 *
 * Tokens last an hour and are renewed before that, usually while somebody is
 * working. Renewing therefore swaps the token and nothing else, a renewal
 * that fails is repeated, and unsaved input outlives a session that ended by
 * itself: {@link useSessionProblem} tells the shell to say so. Only a clear
 * answer ends a session; a service that does not answer ends nothing (#521).
 */
import {
  ApiError,
  TENANT_SUSPENDED,
  kernelText,
  useSessionStore,
  useUiStore,
  hasUnsavedChanges,
  subscribeToUnsavedChanges,
} from "@justerp/engine";
import { useSyncExternalStore } from "react";
import { connectSession, getApi } from "./api.js";
import {
  AuthServiceError,
  getAuthClient,
  tokenTenant,
  tokenUser,
  type AuthUser,
} from "./authClient.js";
import { isSignOutPending, onPendingSignOut } from "./pendingSignOut.js";
import { announceSession, onSessionEvent } from "./sessionChannel.js";

/** Refresh the access token this long before it expires. */
const REFRESH_MARGIN_MS = 60_000;
/** Never schedule refreshes closer together than this. */
const MIN_REFRESH_DELAY_MS = 5_000;
/** Longest wait between two attempts to repeat a failed refresh. */
const MAX_RETRY_DELAY_MS = 60_000;

/**
 * What stands between this tab and its work. While input keeps the tab from
 * simply signing out: the session is over, or it moved to another tenant. Or
 * nobody can say, because the sign-in service or the API does not answer. Or
 * somebody is signed in and can't work: their tenant is suspended, or they
 * have none (any more).
 */
export type SessionProblem = "ended" | "tenant" | "unavailable" | "suspended" | "no_tenant";

/** Whether nobody judged the request: no connection, or a server in trouble. */
export function isUnanswered(caught: unknown): boolean {
  if (caught instanceof ApiError || caught instanceof AuthServiceError) return caught.status >= 500;
  // What `fetch` rejects with, and an own time limit that has passed.
  return caught instanceof TypeError || (caught instanceof Error && caught.name === "AbortError");
}

/** A refused request that must not be sent again: it belongs to the session before. */
export class SessionMovedError extends ApiError {
  constructor(message: string) {
    super(401, message);
    this.name = "SessionMovedError";
  }
}

/** A refused request whose token could not be renewed, because nobody answered. */
export class SessionUnavailableError extends ApiError {
  constructor(message: string) {
    super(503, message);
    this.name = "SessionUnavailableError";
  }
}

let problem: SessionProblem | null = null;
const problemListeners = new Set<() => void>();

function setProblem(next: SessionProblem | null): void {
  if (problem === next) return;
  problem = next;
  for (const listener of problemListeners) listener();
}

function subscribeToProblem(listener: () => void): () => void {
  problemListeners.add(listener);
  return () => problemListeners.delete(listener);
}

export function useSessionProblem(): SessionProblem | null {
  return useSyncExternalStore(subscribeToProblem, () => problem);
}

/** Settles when what stands between this tab and its work has changed. */
function nextProblem(): Promise<void> {
  return new Promise((resolve) => {
    const stop = subscribeToProblem(() => {
      stop();
      resolve();
    });
  });
}

/** Whether the page was kept although the session is no longer in its tenant. */
function isPageOfAnotherTenant(): boolean {
  return problem === "tenant" || problem === "no_tenant";
}

/** Any clear answer ends the outage, also a refusal: "you stay signed in" must not outlive it. */
function endOutage(): void {
  if (problem === "unavailable") setProblem(null);
}

let refreshTimer: ReturnType<typeof setTimeout> | null = null;
/** When the next refresh is due (epoch ms); null without a session to refresh. */
let refreshDueAt: number | null = null;
let failedRefreshes = 0;
/** The refresh under way; everybody who needs a new token waits for the same one. */
let refreshing: Promise<void> | null = null;
/** Refused writes waiting for a new token: what they were sending is still on the page. */
let refusedWrites = 0;
/** The token a refresh is just trying out: being refused, it can not be renewed. */
let tokenOnTrial: string | null = null;

function cancelRefresh(): void {
  if (refreshTimer !== null) clearTimeout(refreshTimer);
  refreshTimer = null;
  refreshDueAt = null;
  failedRefreshes = 0;
}

function scheduleRefresh(delay: number): void {
  if (refreshTimer !== null) clearTimeout(refreshTimer);
  refreshDueAt = Date.now() + delay;
  refreshTimer = setTimeout(refreshIfDue, delay);
}

/** Timers stand still while a laptop sleeps, so waking up asks here too. */
function refreshIfDue(): void {
  if (refreshDueAt === null || Date.now() < refreshDueAt) return;
  void refreshAccessToken().catch(() => undefined);
}

/** No answer from the server says nothing about the session: ask again soon. */
function retryRefresh(caught: unknown): void {
  if (!isUnanswered(caught)) endOutage();
  // What is known about the session is more useful than that it can't be renewed.
  else if (problem === null) setProblem("unavailable");
  failedRefreshes += 1;
  scheduleRefresh(Math.min(MIN_REFRESH_DELAY_MS * 2 ** (failedRefreshes - 1), MAX_RETRY_DELAY_MS));
}

/**
 * Counts ended sessions: an answer that was still under way when its session
 * ended must not bring that session back.
 */
let endedSessions = 0;

/** Forget the session in this tab. The cleanup follows from the store change. */
export function endSession(): void {
  cancelRefresh();
  setProblem(null);
  // Without a session there is nothing to end, and a sign-in under way must
  // not take this for the end of its own.
  if (useSessionStore.getState().userId === null) return;
  endedSessions += 1;
  useSessionStore.getState().clearSession();
}

/** Keep the page with its unsaved input, say why it can not be saved, and look again. */
function keepPage(reason: SessionProblem): void {
  setProblem(reason);
  scheduleRefresh(MAX_RETRY_DELAY_MS);
}

/** Nobody can work here now. Look again from time to time: it may be reopened. */
function tenantSuspended(): void {
  setProblem("suspended");
  scheduleRefresh(MAX_RETRY_DELAY_MS);
}

/**
 * Somebody was put out of the tenant they last chose, and the session went on
 * in another. Say so once: choosing that one makes it the stored one, which
 * also keeps them there when the first lets them in again.
 */
async function settleIn(tenantId: string, left: string): Promise<void> {
  const [tenants] = await Promise.all([
    getApi()
      .listTenants()
      .catch(() => []),
    getApi()
      .switchTenant(tenantId)
      .catch(() => undefined),
  ]);
  const current = tenants.find((tenant) => tenant.id === tenantId)?.name ?? tenantId;
  const text = await kernelText("auth.session.left_tenant");
  useUiStore.getState().pushToast({
    title: text.replace("{left}", () => left).replace("{current}", () => current),
    variant: "info",
    stays: true,
  });
}

/**
 * Mirror the sidecar session into the engine session store for API calls:
 * fetch an access token (JWT with the kernel claims), then `/me`. A user
 * without any membership (a brand-new invitee, or somebody every tenant has
 * put out) keeps the token with an empty tenant: enough for the invitation
 * endpoints, never signed in to the shell.
 */
async function syncSession(
  user: AuthUser | null,
  leavingTenant: boolean,
  run: RefreshRun,
  askAgain = true,
): Promise<void> {
  if (user === null) {
    if (hasUnsavedChanges()) keepPage("ended");
    else endSession();
    return;
  }
  // Somebody else signed in with the shared cookie: the previous user's
  // screens go first, so none of their state carries over.
  const previous = useSessionStore.getState().userId;
  if (previous !== null && previous !== user.id) {
    const heldInput = hasUnsavedChanges() || refusedWrites > 0;
    endSession();
    if (heldInput) tellInputRemoved();
  }
  run.session = endedSessions;
  const { token, expiresAt } = await getAuthClient().accessToken();
  if (run.session !== endedSessions) return;
  if ((tokenUser(token) ?? user.id) !== user.id) {
    // Somebody else signed in between the two answers. Their token must not
    // work under this user's name.
    if (!askAgain) throw new Error("the session changed hands");
    return syncSession(await getAuthClient().getUser(), leavingTenant, run, false);
  }

  const current = useSessionStore.getState();
  const tenant = tokenTenant(token);
  const signedIn = current.userId === user.id && (current.tenantId ?? "") !== "";
  const sameTenant = signedIn && current.tenantId === tenant;
  const holdsInput = hasUnsavedChanges() || refusedWrites > 0 || isPageOfAnotherTenant();
  if (signedIn && !sameTenant && !leavingTenant && holdsInput) {
    // Another tab switched the tenant, or this one was withdrawn; the input
    // here belongs to the old one.
    keepPage(tenant === null ? "no_tenant" : "tenant");
    return;
  }
  // The API client reads the token from the store, so it goes in before
  // `/me`. A renewed token keeps tenant and roles: without a tenant the app
  // counts as signed out, and every open form would be gone.
  useSessionStore.getState().setSession({
    tenantId: sameTenant && tenant !== null ? tenant : "",
    userId: user.id,
    email: user.email,
    accessToken: token,
    ...(sameTenant ? { roles: current.roles, platformAdmin: current.platformAdmin } : {}),
  });
  const failedBefore = failedRefreshes;
  failedRefreshes = 0;
  scheduleRefresh(Math.max(expiresAt - Date.now() - REFRESH_MARGIN_MS, MIN_REFRESH_DELAY_MS));
  if (tenant === null) {
    setProblem("no_tenant");
    return;
  }
  // An outage, or a suspension, is over when the API has answered too.
  if (problem !== "unavailable" && problem !== "suspended") setProblem(null);
  tokenOnTrial = token;
  try {
    const me = await getApi().getMe();
    if (run.session !== endedSessions) return;
    setProblem(null);
    useSessionStore.getState().setSession({
      tenantId: me.tenant_id,
      userId: me.user_id,
      email: user.email,
      accessToken: token,
      roles: Array.isArray(me.roles) ? me.roles : [],
      platformAdmin: me.platform_admin,
    });
    if (typeof me.left_tenant === "string") void settleIn(me.tenant_id, me.left_tenant);
  } catch (caught) {
    if (caught instanceof ApiError && caught.type === TENANT_SUSPENDED) {
      if (run.session === endedSessions) tenantSuspended();
      return;
    }
    // Counts on, so that a server in trouble is asked less and less often.
    failedRefreshes = failedBefore;
    throw caught;
  } finally {
    tokenOnTrial = null;
  }
}

interface RefreshRun {
  /** The count of ended sessions that belongs to the session being renewed. */
  session: number;
}

/** Run one refresh; a failure is repeated until it succeeds or the session ends. */
async function refresh(user: AuthUser | null | undefined, leavingTenant: boolean): Promise<void> {
  const run: RefreshRun = { session: endedSessions };
  try {
    const current = user === undefined ? await getAuthClient().getUser() : user;
    await syncSession(current, leavingTenant, run);
  } catch (caught) {
    // Whoever signed out meanwhile has nothing left to renew.
    if (run.session === endedSessions) retryRefresh(caught);
    throw caught;
  }
}

function startRefresh(user?: AuthUser | null, leavingTenant = false): Promise<void> {
  const run = refresh(user, leavingTenant).finally(() => {
    if (refreshing === run) refreshing = null;
  });
  refreshing = run;
  return run;
}

/**
 * Fetch a fresh access token for the current session and mirror it into
 * the session store. Pass the user when the sidecar has just named them.
 */
export function refreshAccessToken(user?: AuthUser | null): Promise<void> {
  if (user !== undefined) return startRefresh(user);
  return refreshing ?? startRefresh();
}

/** What another tab changed is not in an answer that is already on its way: ask anew. */
async function refreshAfterChange(leavingTenant = false): Promise<void> {
  await refreshing?.catch(() => undefined);
  await startRefresh(undefined, leavingTenant);
}

/**
 * After `POST /session/switch-tenant`: a token carrying the new tenant. The
 * engine's token claims (`erp_core.kernel.claims`) re-read the stored active
 * tenant for every token (`ARCHITECTURE.md` §15.1), so the store lands on the
 * new tenant without a full sign-in.
 */
export function refreshSessionAfterSwitch(): Promise<void> {
  return refreshAfterChange(true);
}

/** Users who signed in in other tabs while this one was signing in. */
const signedInElsewhere = new Set<string>();

/** Sign in with the sidecar and start the session of that user here. */
export async function startSession(signIn: () => Promise<AuthUser>): Promise<void> {
  // From before the request: the other tab may hear of its sign-in first.
  signedInElsewhere.clear();
  const user = await signIn();
  announceSession({ type: "signed-in", userId: user.id });
  await startRefresh(user);
  // Two sign-ins at the same moment: the shared cookie belongs to the later
  // one, and only the sidecar knows which that was.
  signedInElsewhere.delete(user.id);
  if (signedInElsewhere.size > 0) await refreshAfterChange();
}

/** Follow the other tabs, the connection and the user's return. Returns the stop function. */
export function watchSession(): () => void {
  const stopEvents = onSessionEvent((event) => {
    const { userId } = useSessionStore.getState();
    if (event.type === "signed-out") {
      if (userId !== null) endSession();
      return;
    }
    if (userId === null) signedInElsewhere.add(event.userId);
    else if (event.userId !== userId || problem !== null) {
      void refreshAfterChange().catch(() => undefined);
    }
  });
  const stopUnsaved = subscribeToUnsavedChanges(() => {
    // Nothing left to protect: carry out what the unsaved input held back.
    if (problem !== null && problem !== "unavailable" && !hasUnsavedChanges()) {
      setProblem(null);
      void refreshAfterChange().catch(() => undefined);
    }
  });
  function onReturn(): void {
    if (document.visibilityState !== "visible") return;
    if (failedRefreshes > 0 || problem !== null) void refreshAccessToken().catch(() => undefined);
    else refreshIfDue();
  }
  window.addEventListener("online", onReturn);
  document.addEventListener("visibilitychange", onReturn);
  return () => {
    stopEvents();
    stopUnsaved();
    window.removeEventListener("online", onReturn);
    document.removeEventListener("visibilitychange", onReturn);
  };
}

/** Another tab hears of a sign-out too, but leaves it to the first one for this long. */
const OTHER_TAB_DELAY_MS = 5_000;

/** Repeat a sign-out until the service has confirmed it. Returns the stop function. */
export function watchSignOut(): () => void {
  let timer: ReturnType<typeof setTimeout> | undefined;
  let asking = false;
  let failed = 0;

  function schedule(delay: number): void {
    clearTimeout(timer);
    timer = setTimeout(() => void ask(), delay);
  }
  async function ask(): Promise<void> {
    clearTimeout(timer);
    if (asking || !isSignOutPending()) return;
    asking = true;
    try {
      await getAuthClient().signOut();
      failed = 0;
    } catch {
      failed += 1;
      schedule(Math.min(MIN_REFRESH_DELAY_MS * 2 ** (failed - 1), MAX_RETRY_DELAY_MS));
    } finally {
      asking = false;
    }
  }
  const stopListening = onPendingSignOut((elsewhere) => {
    if (elsewhere) schedule(OTHER_TAB_DELAY_MS);
    else void ask();
  });
  const onOnline = (): void => void ask();
  window.addEventListener("online", onOnline);
  void ask();
  return () => {
    clearTimeout(timer);
    stopListening();
    window.removeEventListener("online", onOnline);
  };
}

/** Whether two tokens are for the same user in the same tenant. */
function isSameSession(token: string, other: string): boolean {
  return tokenUser(token) === tokenUser(other) && tokenTenant(token) === tokenTenant(other);
}

/** Whether the session has not moved on since `token` was used. */
function isStillThisSession(token: string): boolean {
  const { accessToken } = useSessionStore.getState();
  return accessToken !== null && isSameSession(accessToken, token);
}

/** The ended session whose lost input has been mentioned: once is enough. */
let toldInputRemovedFor = 0;

/** Says until it is closed that another user's sign-in took the input with it. */
function tellInputRemoved(): void {
  if (toldInputRemovedFor === endedSessions) return;
  toldInputRemovedFor = endedSessions;
  void kernelText("auth.session.input_removed").then((title) =>
    useUiStore.getState().pushToast({ title, variant: "error", stays: true }),
  );
}

/** Says in the user's language that a refused request was not sent again. */
async function sessionMoved(isWrite: boolean, refused: string): Promise<SessionMovedError> {
  const { accessToken } = useSessionStore.getState();
  if (isWrite && accessToken !== null && tokenUser(accessToken) !== tokenUser(refused)) {
    tellInputRemoved();
    return new SessionMovedError(await kernelText("auth.session.input_removed"));
  }
  const text = await kernelText("auth.session.not_sent");
  // The page that would show the error is gone, unless it was kept for its input.
  if (isWrite && !isPageOfAnotherTenant()) {
    useUiStore.getState().pushToast({ title: text, variant: "error" });
  }
  return new SessionMovedError(text);
}

connectSession({
  renewToken: async (refused, isWrite) => {
    if (refused === tokenOnTrial) return null;
    let failure: unknown = null;
    // Unless another request had it renewed while this one was under way. A
    // renewal that still runs may be for another user, so it is waited for:
    // the store says only afterwards whose session this is now.
    if (refreshing !== null || useSessionStore.getState().accessToken === refused) {
      if (isWrite) refusedWrites += 1;
      failure = await refreshAccessToken().then(
        () => null,
        (caught: unknown) => caught,
      );
      if (isWrite) refusedWrites -= 1;
    }
    const { accessToken } = useSessionStore.getState();
    if (
      isPageOfAnotherTenant() ||
      (accessToken !== null && !isSameSession(accessToken, refused))
    ) {
      throw await sessionMoved(isWrite, refused);
    }
    if (isUnanswered(failure) && accessToken === refused) {
      throw new SessionUnavailableError(await kernelText("auth.session.unavailable_request"));
    }
    return accessToken;
  },
  tenantSuspended: (refused) => {
    // A late answer says nothing about the tenant somebody has switched to since.
    // Once it is known, a page that keeps asking must not put off the next look.
    if (problem !== "suspended" && isStillThisSession(refused)) tenantSuspended();
  },
  whenReopened: async (refused) => {
    if (refused === tokenOnTrial || !isStillThisSession(refused)) return false;
    while (problem === "suspended") await nextProblem();
    return problem === null && isStillThisSession(refused);
  },
  keepsPage: () => {
    // The sidecar could not be asked: that is no reason to sign out.
    if (failedRefreshes > 0) return true;
    endOutage();
    if (problem === null && hasUnsavedChanges()) keepPage("ended");
    return problem !== null;
  },
});
