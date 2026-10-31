import type { JSX } from "react";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { AuthProvider, RequireAuth } from "./app/auth.js";
import { AppShell } from "./app/AppShell.js";
import { HomePage } from "./app/HomePage.js";
import { LoginPage } from "./app/LoginPage.js";
import { FormPage, ListPage } from "./views/pages.js";
import { WidgetGallery } from "./gallery.js";

/** Route table without the browser router, so tests can mount it in memory. */
export function AppRoutes(): JSX.Element {
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route
        element={
          <RequireAuth>
            <AppShell />
          </RequireAuth>
        }
      >
        <Route path="/" element={<HomePage />} />
        <Route path="/app/:entity" element={<ListPage />} />
        <Route path="/app/:entity/new" element={<FormPage />} />
        <Route path="/app/:entity/:id" element={<FormPage />} />
      </Route>
      <Route path="*" element={<p role="alert">Page not found.</p>} />
    </Routes>
  );
}

/**
 * App shell: auth session, metadata routes, and the `?gallery` widget
 * playground in dev. Real navigation lands in ticket #40.
 */
export function App(): JSX.Element {
  if (import.meta.env.DEV && window.location.search.includes("gallery")) {
    return <WidgetGallery />;
  }
  return (
    <AuthProvider>
      <BrowserRouter>
        <AppRoutes />
      </BrowserRouter>
    </AuthProvider>
  );
}
