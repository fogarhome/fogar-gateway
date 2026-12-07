import { describe, expect, it } from 'vitest'
import { ApiError } from '@/api/http'
import { jobText, manualSteps, newer, pluginError } from './plugin'

describe('newer: como cli/tools.py', () => {
  it.each([
    ['0.10.0', '0.9.9', true],
    ['1.0.0', '1.0.0', false],
    ['0.9.0', '0.10.0', false],
    ['1.2.0', '1.2', true], // como las tuplas de Python: la más larga gana si la otra es su prefijo
    ['1.2', '1.2.0', false],
  ])('%s > %s → %s', (a, b, esperado) => {
    expect(newer(a, b)).toBe(esperado)
  })

  it('false si alguna no es una versión', () => {
    expect(newer('1.0.0', null)).toBe(false)
    expect(newer(null, '1.0.0')).toBe(false)
    expect(newer('1.0.0-beta', '0.9.0')).toBe(false)
    expect(newer(undefined, undefined)).toBe(false)
  })
})

describe('textos fijos', () => {
  it('los comandos a mano, como manual_steps de cli/plugin.py', () => {
    expect(manualSteps('0.3.0')).toEqual([
      'gh release download v0.3.0 -R fogarhome/fogar-openclaw -p fogarhome-openclaw-plugin-fogar-0.3.0.tgz -p SHA256SUMS',
      'sha256sum -c --ignore-missing SHA256SUMS',
      'openclaw plugins install npm-pack:./fogarhome-openclaw-plugin-fogar-0.3.0.tgz --force',
    ])
  })

  it('la instalación: en curso, hecha y fallida con su motivo; un motivo desconocido no se enseña', () => {
    const base = { version: '0.3.0', started_at: 'x' }
    expect(jobText({ ...base, status: 'installing' })).toContain('Instalando el plugin 0.3.0')
    expect(jobText({ ...base, status: 'done' })).toBe('Plugin 0.3.0 instalado.')
    expect(jobText({ ...base, status: 'failed', reason: 'checksum_mismatch' })).toContain('No se ha instalado nada')
    expect(jobText({ ...base, status: 'failed', reason: '<b>raro</b>' })).not.toContain('raro')
  })

  it('un error de la API es un texto fijo por código, nunca el detail del servidor', () => {
    const conDetalle = (status: number, code: string) => new ApiError('conflict', status, code, { code, extra: 'texto del servidor' })
    expect(pluginError(conDetalle(409, 'install_in_progress'))).toBe('Ya hay una instalación en marcha. Espera a que acabe.')
    expect(pluginError(conDetalle(422, 'unknown_version'))).toContain('Comprobar ahora')
    expect(pluginError(conDetalle(503, 'audit_unavailable'))).toContain('no se ha instalado nada')
    // Un 422 de validación trae una lista como detail: queda en el texto genérico.
    expect(pluginError(new ApiError('invalid', 422, 'Unprocessable Entity'))).toBe('No he podido hacerlo. Prueba otra vez en unos segundos.')
    expect(pluginError(new ApiError('server', 500, 'Traceback: boom'))).not.toContain('boom')
  })
})
