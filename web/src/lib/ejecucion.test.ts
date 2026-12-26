import { expect, it } from 'vitest'
import type { AgentExecution } from '@/api/types'
import { dondeEjecuta } from './ejecucion'

it.each<[AgentExecution['terminal'], AgentExecution['files'], string]>([
  ['server', 'server', 'En el servidor, sin caja'],
  ['server', 'sandbox', 'En el servidor, sin caja'],
  ['sandbox', 'sandbox', 'En una caja'],
  ['node', 'server', 'En otro equipo, pero abre archivos del servidor'],
  ['none', 'server', 'Sin terminal, pero abre archivos del servidor'],
  ['none', 'sandbox', 'Sin terminal'],
  ['none', 'none', 'Sin terminal'],
])('terminal %s y archivos %s: %s', (terminal, files, texto) => {
  expect(dondeEjecuta({ agent: 'a', terminal, files })).toBe(texto)
})
