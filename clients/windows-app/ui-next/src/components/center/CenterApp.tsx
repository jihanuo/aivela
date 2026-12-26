import { useEffect, useRef, useState } from "react"
import { LogOut, Minus, PanelLeft } from "lucide-react"
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarGroup,
  SidebarGroupContent,
  SidebarGroupLabel,
  SidebarHeader,
  SidebarInset,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarProvider,
  SidebarRail,
  SidebarTrigger,
} from "@/components/ui/sidebar"
import { ScrollArea } from "@/components/ui/scroll-area"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { TooltipProvider } from "@/components/ui/tooltip"
import { Toaster } from "@/components/ui/sonner"
import { toast } from "sonner"
import { BrandMark } from "@/components/brand/BrandMark"
import { sendCommand } from "@/bridge/ipc"
import { NAV_ITEMS, type PageId } from "@/components/center/navigation"
import { StatusDot, safeLogText } from "@/components/center/primitives"
import { HomePage } from "@/pages/HomePage"
import { TasksPage } from "@/pages/TasksPage"
import { HistoryPage } from "@/pages/HistoryPage"
import { VoicePage } from "@/pages/VoicePage"
import { AppearancePage } from "@/pages/AppearancePage"
import { PrivacyPage } from "@/pages/PrivacyPage"
import { ModelsPage } from "@/pages/ModelsPage"
import { AdvancedPage } from "@/pages/AdvancedPage"
import { Onboarding } from "@/pages/Onboarding"
import { usePresentation, usePresentationStore } from "@/stores/presentation"
import { useHostThemeSync, useT } from "@/hooks/useT"

function pageFor(id: PageId, navigate: (p: PageId) => void) {
  switch (id) {
    case "home":
      return <HomePage onNavigate={navigate} />
    case "tasks":
      return <TasksPage />
    case "history":
      return <HistoryPage />
    case "voice":
      return <VoicePage />
    case "appearance":
      return <AppearancePage />
    case "privacy":
      return <PrivacyPage />
    case "models":
      return <ModelsPage />
    case "advanced":
      return <AdvancedPage />
  }
}

function startDrag(e: React.MouseEvent) {
  if (e.button !== 0) return
  const target = e.target as HTMLElement | null
  if (target?.closest("button, input, textarea, select, a, [role='button'], [data-no-drag]")) return
  sendCommand({ cmd: "drag" })
}

export function CenterApp({ initialPage }: { initialPage?: PageId } = {}) {
  useHostThemeSync()
  const t = useT()
  const raw = usePresentationStore((s) => s.raw)
  const state = usePresentation((s) => s)
  const [page, setPage] = useState<PageId>(() => initialPage ?? (raw?.manager_tab === "history" ? "history" : "home"))
  const [quitOpen, setQuitOpen] = useState(false)
  const lastTab = useRef<string | null>(raw?.manager_tab ?? null)
  const lastNavigation = useRef<number | null>(null)
  const seenEntries = useRef<number | null>(null)

  useEffect(() => {
    const tab = raw?.manager_tab ?? "settings"
    if (tab !== lastTab.current || raw?.navigation_seq !== lastNavigation.current) {
      if (tab === "history" || tab === "tasks") setPage(tab)
      else if (lastTab.current === "history" || lastTab.current === "tasks") setPage("home")
    }
    lastTab.current = tab
    lastNavigation.current = raw?.navigation_seq ?? null
  }, [raw?.manager_tab, raw?.navigation_seq])

  useEffect(() => {
    const entries = raw?.entries ?? []
    if (seenEntries.current === null) {
      seenEntries.current = entries.length
      return
    }
    const fresh = entries.slice(seenEntries.current)
    seenEntries.current = entries.length
    for (const e of fresh) {
      if (e.role === "error") {
        const text = safeLogText(e.text, 220)
        if (text) toast.error(text)
      }
    }
  }, [raw?.entries])

  const consent = raw?.consent ?? null
  useEffect(() => {
    if (consent) {
      // Keep the consent dialog visible; no automatic answer.
    }
  }, [consent])

  if (!raw) {
    return (
      <div className="flex h-full items-center justify-center gap-3 bg-background text-muted-foreground">
        <BrandMark size="md" />
        <span className="text-[13px]">{t("status.starting")}</span>
      </div>
    )
  }

  const onboarded = raw.settings?.onboarded !== false
  if (!onboarded) {
    return (
      <TooltipProvider>
        <div className="h-full">
          <Onboarding />
          <Toaster theme={state.resolvedDark ? "dark" : "light"} position="bottom-right" />
        </div>
      </TooltipProvider>
    )
  }

  const connTone =
    state.connection === "connected" ? "success" : state.connection === "reconnecting" ? "warning" : "danger"
  const connLabel =
    state.connection === "connected"
      ? t("status.connected")
      : state.connection === "reconnecting"
        ? t("status.reconnecting")
        : t("status.disconnected")
  const pageTitle = t(NAV_ITEMS.find((n) => n.id === page)?.labelKey ?? "nav.home")
  const general = NAV_ITEMS.filter((n) => n.group === "general")
  const setup = NAV_ITEMS.filter((n) => n.group === "setup")

  return (
    <TooltipProvider>
      <div
        className="flex h-full min-h-0 flex-col overflow-hidden bg-background"
        data-testid="center-app"
      >
        <SidebarProvider className="min-h-0 flex-1 overflow-hidden bg-background">
          <Sidebar collapsible="icon" variant="sidebar">
            <SidebarHeader className="border-b border-sidebar-border px-3 py-3" onMouseDown={startDrag}>
              <div className="flex items-center gap-2.5 overflow-hidden">
                <BrandMark size="md" />
                <div className="min-w-0 group-data-[collapsible=icon]:hidden">
                  <div className="truncate font-heading text-[13.5px] font-semibold text-sidebar-foreground">Aivela</div>
                  <div className="truncate text-[11px] text-muted-foreground">{t("app.subtitle")}</div>
                </div>
              </div>
            </SidebarHeader>
            <SidebarContent>
              <SidebarGroup>
                <SidebarGroupLabel>{t("nav.groupGeneral")}</SidebarGroupLabel>
                <SidebarGroupContent>
                  <SidebarMenu>
                    {general.map((item) => {
                      const Icon = item.icon
                      return (
                        <SidebarMenuItem key={item.id}>
                          <SidebarMenuButton
                            isActive={page === item.id}
                            tooltip={t(item.labelKey)}
                            onClick={() => setPage(item.id)}
                            className="rounded-xl"
                          >
                            <Icon className="size-4" />
                            <span>{t(item.labelKey)}</span>
                          </SidebarMenuButton>
                        </SidebarMenuItem>
                      )
                    })}
                  </SidebarMenu>
                </SidebarGroupContent>
              </SidebarGroup>
              <SidebarGroup>
                <SidebarGroupLabel>{t("nav.groupSetup")}</SidebarGroupLabel>
                <SidebarGroupContent>
                  <SidebarMenu>
                    {setup.map((item) => {
                      const Icon = item.icon
                      return (
                        <SidebarMenuItem key={item.id}>
                          <SidebarMenuButton
                            isActive={page === item.id}
                            tooltip={t(item.labelKey)}
                            onClick={() => setPage(item.id)}
                            className="rounded-xl"
                          >
                            <Icon className="size-4" />
                            <span>{t(item.labelKey)}</span>
                          </SidebarMenuButton>
                        </SidebarMenuItem>
                      )
                    })}
                  </SidebarMenu>
                </SidebarGroupContent>
              </SidebarGroup>
            </SidebarContent>
            <SidebarFooter className="border-t border-sidebar-border p-2">
              <p className="px-2 pb-1.5 text-[11px] leading-4 text-muted-foreground group-data-[collapsible=icon]:hidden">
                {t("nav.closeNote")}
              </p>
              <SidebarMenu>
                <SidebarMenuItem>
                  <SidebarMenuButton
                    tooltip={t("nav.quit")}
                    onClick={() => setQuitOpen(true)}
                    className="rounded-xl text-muted-foreground hover:text-danger"
                  >
                    <LogOut className="size-4" />
                    <span>{t("nav.quit")}</span>
                  </SidebarMenuButton>
                </SidebarMenuItem>
              </SidebarMenu>
            </SidebarFooter>
            <SidebarRail />
          </Sidebar>

          <SidebarInset className="min-h-0 min-w-0 overflow-hidden">
            <header
              className="flex h-12 shrink-0 items-center gap-2.5 border-b border-border px-3 select-none"
              onMouseDown={startDrag}
              data-testid="center-header"
            >
              <SidebarTrigger className="rounded-lg" aria-label={t("nav.collapse")}>
                <PanelLeft className="size-4" />
              </SidebarTrigger>
              <div className="text-[13px] font-medium text-foreground">{pageTitle}</div>
              <span className="flex-1" />
              <div className="flex items-center gap-1.5 rounded-full bg-muted px-2.5 py-1 text-[11px] font-medium text-muted-foreground">
                <StatusDot tone={connTone} />
                {connLabel}
              </div>
              <Button
                variant="ghost"
                size="icon-sm"
                className="rounded-lg"
                aria-label={t("common.close")}
                title={t("common.close")}
                onClick={() => sendCommand({ cmd: "hide" })}
              >
                <Minus className="size-4" />
              </Button>
            </header>
            <ScrollArea className="min-h-0 flex-1">
              <div className="mx-auto w-full max-w-[820px] px-6 py-6 pb-10" data-testid="center-page">
                <div key={page} className="page-enter">
            {pageFor(page, setPage)}
          </div>
              </div>
            </ScrollArea>
          </SidebarInset>
        </SidebarProvider>

        <Dialog open={!!consent} onOpenChange={() => {}}>
          <DialogContent
            showCloseButton={false}
            className="sm:max-w-[420px]"
            onEscapeKeyDown={(e) => e.preventDefault()}
            onPointerDownOutside={(e) => e.preventDefault()}
            onInteractOutside={(e) => e.preventDefault()}
          >
            <DialogHeader>
              <DialogTitle>{t("dialogs.consentTitle")}</DialogTitle>
              <DialogDescription>{t("dialogs.consentDesc")}</DialogDescription>
            </DialogHeader>
            <ul className="flex flex-col gap-1.5">
              {(consent && consent.length ? consent : [t("dialogs.consentDefault")]).map((name, i) => (
                <li key={i} className="rounded-lg bg-muted px-3 py-2 text-[12.5px] font-medium text-foreground">
                  {name}
                </li>
              ))}
            </ul>
            <p className="text-[12px] text-muted-foreground">{t("dialogs.consentNote")}</p>
            <DialogFooter>
              <Button variant="ghost" className="rounded-full" onClick={() => sendCommand({ cmd: "consent_decline" })}>
                {t("dialogs.consentCancel")}
              </Button>
              <Button className="rounded-full" onClick={() => sendCommand({ cmd: "consent_accept" })}>
                {t("dialogs.consentAccept")}
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>

        <Dialog open={quitOpen} onOpenChange={setQuitOpen}>
          <DialogContent className="sm:max-w-[400px]">
            <DialogHeader>
              <DialogTitle>{t("dialogs.quitTitle")}</DialogTitle>
              <DialogDescription>{t("dialogs.quitDesc")}</DialogDescription>
            </DialogHeader>
            <DialogFooter>
              <Button variant="ghost" className="rounded-full" onClick={() => setQuitOpen(false)}>
                {t("dialogs.quitCancel")}
              </Button>
              <Button
                variant="destructive"
                className="rounded-full"
                onClick={() => {
                  setQuitOpen(false)
                  sendCommand({ cmd: "quit" })
                }}
              >
                {t("dialogs.quitConfirm")}
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>

        <Toaster theme={state.resolvedDark ? "dark" : "light"} position="bottom-right" />
      </div>
    </TooltipProvider>
  )
}
