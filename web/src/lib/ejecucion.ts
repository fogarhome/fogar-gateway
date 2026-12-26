import type { AgentExecution } from '@/api/types'

/** Dónde ejecuta un agente, en una frase. Lo que toca el servidor se dice siempre. */
export function dondeEjecuta({ terminal, files }: AgentExecution): string {
  if (terminal === 'server') return 'En el servidor, sin caja'
  const donde = terminal === 'sandbox' ? 'En una caja' : terminal === 'node' ? 'En otro equipo' : 'Sin terminal'
  return files === 'server' ? `${donde}, pero abre archivos del servidor` : donde
}
