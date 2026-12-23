import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { deviceName, installationId } from './device'

describe('deviceName', () => {
  it('navegador y sistema', () => {
    expect(deviceName('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15')).toBe('Safari en Mac')
    expect(deviceName('Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Version/18.0 Mobile/15E148 Safari/604.1')).toBe('Safari en iPhone')
    expect(deviceName('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36 Edg/131.0')).toBe('Edge en Windows')
    expect(deviceName('Mozilla/5.0 (Linux; Android 15) AppleWebKit/537.36 Chrome/131.0 Mobile Safari/537.36')).toBe('Chrome en Android')
    expect(deviceName('curl/8')).toBe('Navegador')
  })
})

describe('installationId', () => {
  beforeEach(() => localStorage.clear())
  afterEach(() => vi.restoreAllMocks())

  it('se crea una vez, con la forma que pide el gateway, y no cambia', () => {
    const id = installationId()
    expect(id).toMatch(/^[0-9a-f]{64}$/)
    expect(installationId()).toBe(id)
    localStorage.clear()
    expect(installationId()).not.toBe(id)
  })

  it('uno guardado que el gateway rechazaría se cambia por otro', () => {
    localStorage.setItem('fogar.installation', 'corto')
    expect(installationId()).toMatch(/^[0-9a-f]{64}$/)
  })

  it('sin poder guardarlo, no hay', () => {
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('bloqueado')
    })
    expect(installationId()).toBeUndefined()
  })
})
