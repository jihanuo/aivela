import { useState } from "react"
import { ArrowRight, CheckCircle2, RotateCcw, Table2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { useLang, useT } from "@/hooks/useT"

/** In-memory training data only. No bridge, document handles or persisted state. */
export function Practice({ onClose }: {onClose(): void}) {
  const t = useT()
  const zh = useLang() === "zh-CN"
  const [step, setStep] = useState(0)
  const [instruction, setInstruction] = useState("")
  const [amount, setAmount] = useState("6000")
  const valid = /^\d{1,6}$/.test(amount) && Number(amount) !== 6000
  const paid = 6000 + Number(amount)
  const sample = zh ? "只算已付款的，先别保存" : "Paid only, do not save"
  const steps = zh ? [
    "选择 C2:C17 的金额，查看华东月报合计。",
    "改为仅计算已付款项目。输入“已付款”或使用示例转写。",
    "手动修改 C7 的金额，接管本次任务。",
    "你正在编辑，任务已暂停。核对金额后手动继续。",
    "核对 C18 的结果。示例结束，未保存到文件。",
  ] : [
    "Select amounts C2:C17 for the East region total.",
    "Type “paid” to filter the report or use the sample transcript.",
    "Edit C7 to take over the task.",
    "Paused for your edit. Review the amount and resume manually.",
    "Check C18. Practice finished. No file was saved.",
  ]
  const reset = () => { setStep(0); setAmount("6000"); setInstruction("") }
  return (
    <section data-testid="onboarding-practice" className="mt-3 rounded-2xl border bg-card p-4 text-sm">
      <header className="flex flex-wrap items-center justify-between gap-2">
        <span className="inline-flex items-center gap-2 font-semibold text-primary">
          <Table2 className="size-4" />{zh ? "示例数据 · 模拟执行" : "Sample data · Simulation"}
        </span>
        <Button size="sm" variant="ghost" onClick={reset}><RotateCcw className="size-3.5" />{zh ? "重置" : "Reset"}</Button>
      </header>
      <p className="text-xs text-muted-foreground">{t("v33.localOnly")}</p>
      <p role="status" aria-atomic="true" className="my-3 font-medium">{Math.min(step+1,4)} / 4 · {steps[step]}</p>
      <table className="mb-3 w-full text-left text-xs tabular-nums">
        <caption className="mb-1 text-left text-muted-foreground">{zh ? "华东月报 · 汇总视图" : "East region · Summary"}</caption>
        <thead className="bg-muted"><tr><th className="p-2">A</th><th>B</th><th>C</th></tr></thead>
        <tbody>
          <tr className="border-b"><td className="p-2">2–6</td><td>{zh ? "已付款" : "Paid"}</td><td>6,000</td></tr>
          <tr className="border-b"><td className="p-2">7</td><td>{zh ? "已付款" : "Paid"}</td><td>
            {step === 2 || step === 3 ? <input aria-label="C7" type="text" inputMode="numeric" maxLength={6}
              className="my-1 w-24 rounded border border-primary bg-background px-2 py-1.5"
              value={amount} onChange={e => {setAmount(e.target.value); setStep(3)}} /> : Number(amount).toLocaleString("en-US")}
          </td></tr>
          <tr className={step >= 2 ? "text-muted-foreground line-through" : ""}><td className="p-2">8–17</td><td>{zh ? "待付款" : "Unpaid"}</td><td>15,000</td></tr>
          <tr className="bg-accent font-semibold"><td className="p-2">18</td><td>{zh ? "合计" : "Total"}</td>
            <td data-testid="practice-total">{step === 0 ? "—" : step === 1 ? "27,000" : step === 4 ? paid.toLocaleString("en-US") : "12,000"}</td></tr>
        </tbody>
      </table>
      {step === 1 && <input className="mb-2 w-full rounded-lg border bg-background px-3 py-2"
        aria-label={t("v33.adjust")} placeholder={sample} value={instruction} onChange={e=>setInstruction(e.target.value)} />}
      {step === 3 && !valid && <p className="text-xs text-warning">{zh ? "输入新的 0–999999 整数金额。" : "Enter a different whole amount from 0 to 999999."}</p>}
      {step === 4 && <p className="my-2 inline-flex items-center gap-2 font-medium text-success">
        <CheckCircle2 className="size-4" />C18 · 27,000 → {paid.toLocaleString("en-US")} · {zh ? "已核对 · 未保存" : "Checked · Unsaved"}
      </p>}
      <div className="flex flex-wrap items-center justify-end gap-2">
        {step < 4 && <Button size="sm" variant="ghost" onClick={onClose}>{zh ? "退出练习" : "Exit practice"}</Button>}
        {step === 0 && <Button size="sm" onClick={()=>setStep(1)}>C2:C17 <ArrowRight className="size-4" /></Button>}
        {step === 1 && <>
          <Button variant="outline" size="sm" onClick={()=>setInstruction(sample)}>{zh ? "填入示例转写" : "Use sample transcript"}</Button>
          <Button size="sm" disabled={![sample,"已付款","只算已付款的","paid","paid only"].some(v=>v.toLowerCase()===instruction.trim().toLowerCase())}
            onClick={()=>setStep(2)}>{t("command.apply")}</Button>
        </>}
        {step === 3 && <Button size="sm" disabled={!valid} onClick={()=>setStep(4)}>{t("task.resume")}</Button>}
        {step === 4 && <Button size="sm" onClick={onClose}>{t("common.done")}</Button>}
      </div>
    </section>
  )
}
