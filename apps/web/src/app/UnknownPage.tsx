import { useI18n } from "@justerp/engine";
import { Button } from "@justerp/ui";
import type { JSX } from "react";
import { matchPath, useLocation, useOutletContext } from "react-router-dom";
import { crashedModules } from "../engine/crashedModules.js";
import type { RuntimeModuleStatus } from "../engine/runtime.js";
import { RuntimeModuleFallback } from "./RuntimeModuleBoundary.js";

/** A module's page while its code or its texts are on their way. */
export function ModulePageLoading(): JSX.Element {
  const { t } = useI18n();
  return (
    <p role="status" className="p-6 text-sm text-muted-foreground">
      {t("shell.page.loading")}
    </p>
  );
}

/**
 * A path no route answers, inside the shell (issues 254, 624). A module installed at run
 * time brings its routes only once its code is in, so "not found" is said last: after what
 * decides which pages there are has arrived, and after ruling out a module that failed.
 */
export function UnknownPage(): JSX.Element {
  const { t } = useI18n();
  const { pathname } = useLocation();
  const runtime = useOutletContext<RuntimeModuleStatus | undefined>();
  const isPageOf = (paths: readonly string[]): boolean =>
    paths.some((path) => matchPath(path, pathname) !== null);

  const crashed = [...crashedModules].find(([, paths]) => isPageOf(paths));
  if (crashed !== undefined) {
    return <RuntimeModuleFallback module={crashed[0]} error={new Error("render failed")} />;
  }
  if (runtime?.isLoading === true) return <ModulePageLoading />;
  const failed = runtime?.failures.find((failure) => isPageOf(failure.paths));
  if (failed !== undefined) {
    return (
      <RuntimeModuleFallback
        module={failed.module}
        error={new Error(failed.reason)}
        missing={failed.missing}
      />
    );
  }
  if (runtime?.isError === true) {
    // Which modules there are is unknown, so this may well be the page of one of them.
    return (
      <div role="alert" className="mx-auto flex w-full max-w-md flex-col items-start gap-3 p-6">
        <p>{t("shell.page.load_failed")}</p>
        <Button type="button" onClick={() => window.location.reload()}>
          {t("error.route.reload")}
        </Button>
      </div>
    );
  }
  return <p role="alert">{t("error.route.not_found")}</p>;
}
