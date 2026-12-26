/* global self, caches -- service worker scope */
/**
 * Switches the web app's service worker off (issue #108): serve this file as
 * `/sw.js` in place of the built one. Browsers fetch it the next time the app
 * is opened; it deletes the stored app files and unregisters itself.
 */
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((names) =>
        Promise.all(
          names
            .filter((name) => name.startsWith("justerp-static-"))
            .map((name) => caches.delete(name)),
        ),
      )
      .then(() => self.registration.unregister()),
  );
});
