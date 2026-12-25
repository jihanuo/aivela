import { useEffect, type RefObject } from "react"
import { sendCommand } from "@/bridge/ipc"
import type { RegionShape } from "@/bridge/contracts"

function round2(v: number) {
  return Math.round(v * 100) / 100
}

function shapeOf(el: Element): RegionShape | null {
  const r = el.getBoundingClientRect()
  if (r.width < 1 || r.height < 1) return null
  const cs = getComputedStyle(el)
  let rad = parseFloat(cs.borderTopLeftRadius)
  if (!Number.isFinite(rad) || rad < 0) rad = 0
  return { x: round2(r.left), y: round2(r.top), w: round2(r.width), h: round2(r.height), r: round2(rad) }
}

function visible(el: Element) {
  const cs = getComputedStyle(el)
  return cs.display !== "none" && cs.visibility !== "hidden" && !el.hasAttribute("hidden")
}

/**
 * Coalesced ResizeObserver → `resize_pill` reporting.
 *
 * The host sizes the frameless window from this message and clips the native
 * material to the reported rounded shapes. Reporting only when the measured
 * key changes prevents a resize feedback loop (§7).
 */
export function useFloatingSize(
  scope: "primary" | "input",
  rootRef: RefObject<HTMLElement | null>,
  depKey: string,
) {
  useEffect(() => {
    if (typeof window === "undefined") return
    const root = rootRef.current
    if (!root) return
    let raf = 0
    let last = ""
    const report = () => {
      const el = rootRef.current
      if (!el) return
      const w = Math.ceil(el.getBoundingClientRect().width)
      const h = Math.ceil(el.getBoundingClientRect().height)
      if (w < 40 || h < 40) return
      const shapes: RegionShape[] = []
      el.querySelectorAll("[data-shape]").forEach((node) => {
        if (!visible(node)) return
        const s = shapeOf(node)
        if (s) shapes.push(s)
      })
      const key = `${w}x${h}|${JSON.stringify(shapes)}`
      if (key === last) return
      last = key
      sendCommand({ cmd: "resize_pill", scope, w, h, regions: shapes })
    }
    const schedule = () => {
      cancelAnimationFrame(raf)
      raf = requestAnimationFrame(report)
    }
    const ro = new ResizeObserver(schedule)
    ro.observe(root)
    el_shapes(root).forEach((node) => ro.observe(node))
    const mo = new MutationObserver(() => {
      el_shapes(root).forEach((node) => ro.observe(node))
      schedule()
    })
    mo.observe(root, { subtree: true, childList: true, attributes: true, attributeFilter: ["class", "hidden", "style"] })
    const fonts = (document as Document & { fonts?: FontFaceSet }).fonts
    fonts?.ready?.then(schedule).catch(() => {})
    schedule()
    return () => {
      ro.disconnect()
      mo.disconnect()
      cancelAnimationFrame(raf)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scope, depKey])
}

function el_shapes(root: HTMLElement) {
  return Array.from(root.querySelectorAll("[data-shape]"))
}
