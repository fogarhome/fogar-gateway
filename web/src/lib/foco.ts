import { nextTick } from 'vue'

/** Tras una acción que quita o desactiva lo pulsado, lleva el foco al primer destino que lo acepte. Si quien usa el panel ya lo movió, no lo toca. */
export async function recuperarFoco(pulsado: Element | null, ...destinos: (() => Element | null | undefined)[]): Promise<void> {
  await nextTick()
  const a = document.activeElement
  if (a && a !== document.body && a !== pulsado && !a.matches(':disabled')) return
  for (const destino of destinos) {
    const el = destino() as HTMLElement | null | undefined
    el?.focus({ preventScroll: true })
    if (el && document.activeElement === el) return
  }
}
