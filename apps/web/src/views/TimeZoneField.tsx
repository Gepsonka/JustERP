import { deviceTimeZone, type WidgetProps } from "@justerp/engine";
import { LinkWidget, type LinkOption } from "@justerp/ui";
import { useMemo, type JSX } from "react";

/** `America/New_York` as people read it; the value keeps the name of the zone. */
const nameOf = (zone: string): string => zone.replaceAll("_", " ");

/** Names without summer time for the server, which refuses them. */
const ABBREVIATIONS = ["CET", "EET", "MET", "WET"];

/** Every zone this browser knows, the one of the device first. */
function allZones(): LinkOption[] {
  const zones = new Set([deviceTimeZone(), ...Intl.supportedValuesOf("timeZone"), "UTC"]);
  for (const name of ABBREVIATIONS) zones.delete(name);
  return [...zones].map((zone) => ({ id: zone, label: nameOf(zone) }));
}

const loadLabel = (zone: string): Promise<string> => Promise.resolve(nameOf(zone));

/** Time zone of a person or a company: searched by name, and may be left empty. */
export function TimeZoneField(props: WidgetProps): JSX.Element {
  const zones = useMemo(() => allZones(), []);
  return <LinkWidget {...props} initialOptions={zones} loadLabel={loadLabel} />;
}
