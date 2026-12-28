import { isDevBuild } from "@justerp/engine";
import {
  type LucideIcon,
  Activity,
  AlarmClock,
  Archive,
  ArrowDown,
  ArrowLeft,
  ArrowLeftRight,
  ArrowRight,
  ArrowUp,
  ArrowUpDown,
  AtSign,
  Award,
  BadgePercent,
  Banknote,
  BarChart3,
  Barcode,
  Bell,
  BellRing,
  BookOpen,
  Bookmark,
  BookPlus,
  Boxes,
  Briefcase,
  Building,
  Building2,
  Calendar,
  CalendarCheck,
  CalendarClock,
  CalendarDays,
  CalendarIcon,
  CalendarRange,
  Camera,
  CarFront,
  ChartColumn,
  ChartLine,
  ChartPie,
  Check,
  CheckCheck,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
  ChevronsUpDown,
  Circle,
  CircleAlert,
  CircleCheck,
  CircleDollarSign,
  CircleHelp,
  CirclePlus,
  CircleQuestionMark,
  CircleX,
  Clipboard,
  ClipboardCheck,
  ClipboardList,
  Clock,
  CloudUpload,
  Cog,
  Coins,
  Compass,
  Contact,
  Container,
  Copy,
  CreditCard,
  Database,
  Download,
  Ellipsis,
  ExternalLink,
  Eye,
  EyeOff,
  Factory,
  FileArchive,
  FileCheck,
  FileCog,
  FileDown,
  FilePlus,
  FileSpreadsheet,
  FileText,
  FileUp,
  Filter,
  Flag,
  Folder,
  FolderOpen,
  FolderPlus,
  Forklift,
  Gauge,
  Gem,
  Gift,
  GitCompareArrows,
  Globe,
  GraduationCap,
  Grid2x2,
  Hammer,
  HandCoins,
  Handshake,
  HardDrive,
  Headset,
  HeartHandshake,
  History,
  Home,
  House,
  IdCard,
  Image,
  Inbox,
  Info,
  Kanban,
  KeyRound,
  Landmark,
  LayoutDashboard,
  LayoutGrid,
  LayoutList,
  LifeBuoy,
  Lightbulb,
  LineChart,
  Link,
  ListChecks,
  ListTodo,
  ListTree,
  LoaderCircle,
  Lock,
  LogIn,
  LogOut,
  Mail,
  MailOpen,
  MapPin,
  Medal,
  Menu,
  MessageCircle,
  MessageSquare,
  Mic,
  Minus,
  Moon,
  MoreHorizontal,
  Newspaper,
  OctagonX,
  Package,
  PackageCheck,
  PackageMinus,
  PackagePlus,
  PackageSearch,
  PanelLeft,
  PanelRight,
  Paperclip,
  Pause,
  PenLine,
  Percent,
  Pencil,
  Phone,
  PhoneCall,
  PieChart,
  PiggyBank,
  Pin,
  PinOff,
  Plane,
  Play,
  Plus,
  Power,
  Printer,
  QrCode,
  Receipt,
  ReceiptText,
  RefreshCw,
  Save,
  Scale,
  ScanLine,
  Search,
  Send,
  SendHorizontal,
  Server,
  Settings,
  Settings2,
  Share2,
  Shield,
  ShieldCheck,
  Ship,
  ShoppingBag,
  ShoppingBasket,
  ShoppingCart,
  SlidersHorizontal,
  Sparkles,
  SquareKanban,
  Stamp,
  Star,
  Store,
  Sun,
  Tag,
  Tags,
  Target,
  Ticket,
  Timer,
  Trash,
  Trash2,
  TrainFront,
  TrendingUp,
  TriangleAlert,
  Truck,
  Undo2,
  Unlock,
  Upload,
  UserCheck,
  UserMinus,
  UserPlus,
  UserRound,
  Users,
  UsersRound,
  Video,
  Wallet,
  Warehouse,
  Webhook,
  Wifi,
  Wrench,
  X,
  Zap,
} from "lucide-react";
import type { ReactElement } from "react";

/**
 * The icons bundled with `@justerp/ui`, keyed by PascalCase Lucide name.
 *
 * This is a static registry of named imports on purpose: importing
 * `* as icons` (or Lucide's `DynamicIcon`) would pull every Lucide icon into
 * the production bundle. Each entry here adds roughly one small SVG module,
 * so keep this list curated — modules that need more icons extend the lookup
 * at registration time with {@link registerIcons} instead.
 */
const defaultIcons = {
  Activity,
  AlarmClock,
  Archive,
  ArrowDown,
  ArrowLeft,
  ArrowLeftRight,
  ArrowRight,
  ArrowUp,
  ArrowUpDown,
  AtSign,
  Award,
  BadgePercent,
  Banknote,
  BarChart3,
  Barcode,
  Bell,
  BellRing,
  BookOpen,
  Bookmark,
  BookPlus,
  Boxes,
  Briefcase,
  Building,
  Building2,
  Calendar,
  CalendarCheck,
  CalendarClock,
  CalendarDays,
  CalendarIcon,
  CalendarRange,
  Camera,
  CarFront,
  ChartColumn,
  ChartLine,
  ChartPie,
  Check,
  CheckCheck,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
  ChevronsUpDown,
  Circle,
  CircleAlert,
  CircleCheck,
  CircleDollarSign,
  CircleHelp,
  CirclePlus,
  CircleQuestionMark,
  CircleX,
  Clipboard,
  ClipboardCheck,
  ClipboardList,
  Clock,
  CloudUpload,
  Cog,
  Coins,
  Compass,
  Contact,
  Container,
  Copy,
  CreditCard,
  Database,
  Download,
  Ellipsis,
  ExternalLink,
  Eye,
  EyeOff,
  Factory,
  FileArchive,
  FileCheck,
  FileCog,
  FileDown,
  FilePlus,
  FileSpreadsheet,
  FileText,
  FileUp,
  Filter,
  Flag,
  Folder,
  FolderOpen,
  FolderPlus,
  Forklift,
  Gauge,
  Gem,
  Gift,
  GitCompareArrows,
  Globe,
  GraduationCap,
  Grid2x2,
  Hammer,
  HandCoins,
  Handshake,
  HardDrive,
  Headset,
  HeartHandshake,
  History,
  Home,
  House,
  IdCard,
  Image,
  Inbox,
  Info,
  Kanban,
  KeyRound,
  Landmark,
  LayoutDashboard,
  LayoutGrid,
  LayoutList,
  LifeBuoy,
  Lightbulb,
  LineChart,
  Link,
  ListChecks,
  ListTodo,
  ListTree,
  LoaderCircle,
  Lock,
  LogIn,
  LogOut,
  Mail,
  MailOpen,
  MapPin,
  Medal,
  Menu,
  MessageCircle,
  MessageSquare,
  Mic,
  Minus,
  Moon,
  MoreHorizontal,
  Newspaper,
  OctagonX,
  Package,
  PackageCheck,
  PackageMinus,
  PackagePlus,
  PackageSearch,
  PanelLeft,
  PanelRight,
  Paperclip,
  Pause,
  PenLine,
  Percent,
  Pencil,
  Phone,
  PhoneCall,
  PieChart,
  PiggyBank,
  Pin,
  PinOff,
  Plane,
  Play,
  Plus,
  Power,
  Printer,
  QrCode,
  Receipt,
  ReceiptText,
  RefreshCw,
  Save,
  Scale,
  ScanLine,
  Search,
  Send,
  SendHorizontal,
  Server,
  Settings,
  Settings2,
  Share2,
  Shield,
  ShieldCheck,
  Ship,
  ShoppingBag,
  ShoppingBasket,
  ShoppingCart,
  SlidersHorizontal,
  Sparkles,
  SquareKanban,
  Stamp,
  Star,
  Store,
  Sun,
  Tag,
  Tags,
  Target,
  Ticket,
  Timer,
  Trash,
  Trash2,
  TrainFront,
  TrendingUp,
  TriangleAlert,
  Truck,
  Undo2,
  Unlock,
  Upload,
  UserCheck,
  UserMinus,
  UserPlus,
  UserRound,
  Users,
  UsersRound,
  Video,
  Wallet,
  Warehouse,
  Webhook,
  Wifi,
  Wrench,
  X,
  Zap,
} satisfies Record<string, LucideIcon>;

/** A name the {@link Icon} component can resolve. */
export type IconName = keyof typeof defaultIcons | (string & {});

/** Icons registered by modules at registration time; they win over built-ins. */
const customIcons = new Map<string, LucideIcon>();

/** Memoised raw name → component (or `null` when unresolvable). */
const resolvedCache = new Map<string, LucideIcon | null>();

/** Names already warned about in development, so each logs only once. */
const warnedNames = new Set<string>();

/** The neutral icon rendered when a name cannot be resolved. */
const FallbackIcon: LucideIcon = CircleQuestionMark;

/**
 * Normalise a metadata icon name to the PascalCase registry key.
 * Accepts `ShoppingCart`, `shopping-cart`, `shopping_cart`, `shopping cart`
 * and `shoppingCart`; anything else is returned best-effort.
 */
function normalizeIconName(name: string): string {
  const parts = name
    .trim()
    .split(/[-_\s]+/)
    .filter((part) => part.length > 0);
  return parts.map((part) => part.charAt(0).toUpperCase() + part.slice(1)).join("");
}

/**
 * Resolve an icon name to its component, or `null` when the name is empty,
 * not a string, or not registered. Pure lookup — it never warns; the
 * {@link Icon} component owns the development warning.
 */
export function resolveIcon(name: unknown): LucideIcon | null {
  if (typeof name !== "string") {
    return null;
  }
  const cached = resolvedCache.get(name);
  if (cached !== undefined) {
    return cached;
  }
  const key = normalizeIconName(name);
  const found =
    key === ""
      ? undefined
      : (customIcons.get(key) ?? (defaultIcons as Record<string, LucideIcon | undefined>)[key]);
  const resolved = found ?? null;
  resolvedCache.set(name, resolved);
  return resolved;
}

/**
 * Extend the icon lookup with module-specific icons, keyed by Lucide-style
 * name (`registerIcons({ MyIcon })`; kebab-case keys work too). Custom icons
 * take precedence over built-ins with the same normalised name.
 *
 * Call this from the module's frontend entrypoint, next to
 * `defineFrontendModule`, so the icons are registered before navigation or
 * metadata referencing them renders.
 */
export function registerIcons(icons: Record<string, LucideIcon>): void {
  for (const [rawName, component] of Object.entries(icons)) {
    const key = normalizeIconName(rawName);
    if (key !== "") {
      customIcons.set(key, component);
    }
  }
  resolvedCache.clear();
}

function warnUnknownIcon(name: unknown): void {
  if (!isDevBuild()) {
    return;
  }
  const key = typeof name === "string" ? name : String(name);
  if (warnedNames.has(key)) {
    return;
  }
  warnedNames.add(key);
  console.warn(`[justerp/ui] Unknown icon "${key}", rendering fallback icon instead.`);
}

export interface IconProps {
  /** Lucide icon name from module metadata, e.g. `"Gift"` or `"shopping-cart"`. */
  name: IconName | null | undefined;
  className?: string;
  /** Makes the icon meaningful: rendered as `role="img"` with this label. */
  "aria-label"?: string;
  /** Makes the icon meaningful: rendered as `role="img"` with this tooltip. */
  title?: string;
}

/**
 * Render a Lucide icon by metadata name.
 *
 * Decorative by default (`aria-hidden`); pass `aria-label` or `title` to make
 * it meaningful (`role="img"`). Unknown, empty or non-string names render a
 * neutral fallback icon (and warn once in development) — never nothing, never
 * a throw.
 */
export function Icon({ name, className, "aria-label": ariaLabel, title }: IconProps): ReactElement {
  const Resolved = resolveIcon(name);
  if (Resolved === null) {
    warnUnknownIcon(name);
    if (ariaLabel !== undefined || title !== undefined) {
      return (
        <FallbackIcon role="img" aria-label={ariaLabel ?? title} className={className}>
          {title !== undefined && ariaLabel === undefined ? <title>{title}</title> : null}
        </FallbackIcon>
      );
    }
    return <FallbackIcon aria-hidden="true" focusable="false" className={className} />;
  }
  if (ariaLabel !== undefined || title !== undefined) {
    return (
      // eslint-disable-next-line react-hooks/static-components -- resolves a component from a static registry; the reference is stable across renders
      <Resolved role="img" aria-label={ariaLabel ?? title} className={className}>
        {title !== undefined && ariaLabel === undefined ? <title>{title}</title> : null}
      </Resolved>
    );
  }
  // eslint-disable-next-line react-hooks/static-components -- resolves a component from a static registry; the reference is stable across renders
  return <Resolved aria-hidden="true" focusable="false" className={className} />;
}

Icon.displayName = "Icon";

export { defaultIcons };
