import {
  Cpu,
  History,
  House,
  ListChecks,
  Mic,
  Palette,
  ShieldCheck,
  Wrench,
  type LucideIcon,
} from "lucide-react"

export type PageId = "home" | "tasks" | "history" | "voice" | "appearance" | "privacy" | "models" | "advanced"

export interface NavItem {
  id: PageId
  labelKey: string
  icon: LucideIcon
  group: "general" | "setup"
}

export const NAV_ITEMS: NavItem[] = [
  { id: "home", labelKey: "nav.home", icon: House, group: "general" },
  { id: "tasks", labelKey: "nav.tasks", icon: ListChecks, group: "general" },
  { id: "history", labelKey: "nav.history", icon: History, group: "general" },
  { id: "voice", labelKey: "nav.voice", icon: Mic, group: "setup" },
  { id: "appearance", labelKey: "nav.appearance", icon: Palette, group: "setup" },
  { id: "privacy", labelKey: "nav.privacy", icon: ShieldCheck, group: "setup" },
  { id: "models", labelKey: "nav.models", icon: Cpu, group: "setup" },
  { id: "advanced", labelKey: "nav.advanced", icon: Wrench, group: "setup" },
]
