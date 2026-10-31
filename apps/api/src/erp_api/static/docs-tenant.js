/* Self-hosted loader for the per-tenant ReDoc page (ARCHITECTURE.md §9.14).
 *
 * The per-tenant OpenAPI document needs the caller's bearer token, which
 * the declarative <redoc> element cannot attach. This script fetches
 * /api/v1/openapi.json with a pasted token and renders the parsed
 * document with the vendored ReDoc bundle. The token lives only in this
 * page's memory: it is never stored, logged, or sent anywhere except the
 * same-origin document fetch.
 */
(function () {
  "use strict";

  function showError(message) {
    var errorEl = document.getElementById("tenant-error");
    errorEl.textContent = message;
  }

  async function load() {
    var tokenEl = document.getElementById("tenant-token");
    var container = document.getElementById("redoc-container");
    var token = tokenEl.value.trim();
    if (!token) {
      showError("Paste a bearer token first.");
      return;
    }
    showError("");
    container.innerHTML = "";
    var response;
    try {
      response = await fetch("/api/v1/openapi.json", {
        headers: { Authorization: "Bearer " + token },
        credentials: "same-origin",
      });
    } catch (err) {
      showError("Could not reach the API.");
      return;
    }
    if (!response.ok) {
      showError("Document request failed: " + response.status + ".");
      return;
    }
    var spec = await response.json();
    Redoc.init(spec, {}, container);
  }

  document.getElementById("tenant-load").addEventListener("click", load);
  document.getElementById("tenant-token").addEventListener("keydown", function (event) {
    if (event.key === "Enter") {
      event.preventDefault();
      load();
    }
  });
})();
