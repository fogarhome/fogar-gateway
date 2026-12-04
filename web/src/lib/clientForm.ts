import type { ClientInput, ClientResponse, OutputMode } from '@/api/types'

// El formulario de un cliente: lo que se edita como texto y su paso a lo que espera el gateway, con la
// misma validación que src/models/admin_schemas.py (rangos y obligatorios).

export interface ClientForm {
  name: string
  client_type: string
  default_agent: string
  allowed_agents: string
  tts_voice: string
  output_mode: OutputMode[]
  stt_language: string
  stt_vad_thold: string
  tts_speed: string
  silence_timeout_s: string
  push_enabled: boolean
  tool_calls_enabled: boolean
  /** #464: el permiso `home:control` (actuar sobre la casa de Home Assistant). */
  home_control: boolean
  /** #480: el permiso `tools:provide` (ofrecer herramientas al agente). */
  tools_provide: boolean
}

const HOME_CONTROL = 'home:control'
const HA_ONLY = ['homeassistant:bridge', 'home:announce'] // solo para un aparato de tipo `ha`
const TOOLS_PROVIDE = 'tools:provide'

const num = (n: number) => String(n).replace('.', ',')

export function toForm(c: ClientResponse): ClientForm {
  return {
    name: c.name,
    client_type: c.client_type ?? '',
    default_agent: c.default_agent ?? '',
    allowed_agents: c.allowed_agents?.join(', ') ?? '',
    tts_voice: c.tts_voice,
    output_mode: [...(c.output_mode ?? [])],
    stt_language: c.stt_language,
    stt_vad_thold: num(c.stt_vad_thold),
    tts_speed: num(c.tts_speed),
    silence_timeout_s: num(c.silence_timeout_s),
    push_enabled: c.push_enabled,
    tool_calls_enabled: c.tool_calls_enabled,
    home_control: c.scopes?.includes(HOME_CONTROL) ?? false,
    tools_provide: c.scopes?.includes(TOOLS_PROVIDE) ?? false,
  }
}

const parse = (v: string) => Number(v.trim().replace(',', '.'))

/** Errores por campo (vacío si todo vale). */
export function validate(f: ClientForm): Partial<Record<keyof ClientForm, string>> {
  const e: Partial<Record<keyof ClientForm, string>> = {}
  const rango = (k: keyof ClientForm, min: number, max: number, entero: boolean, minAbierto = false) => {
    const v = parse(f[k] as string)
    const ok = Number.isFinite(v) && (minAbierto ? v > min : v >= min) && v <= max && (!entero || Number.isInteger(v))
    if (!ok) e[k] = `${entero ? 'Un número entero' : 'Un número'} ${minAbierto ? 'mayor que' : 'de'} ${num(min)}${minAbierto ? ' y hasta' : ' a'} ${num(max)}.`
  }
  if (!f.name.trim() || f.name.trim().length > 200) e.name = 'Entre 1 y 200 caracteres.'
  if (!f.tts_voice.trim()) e.tts_voice = 'Pon el nombre de una voz.'
  if (!f.stt_language.trim()) e.stt_language = 'Pon un idioma, por ejemplo «es».'
  rango('stt_vad_thold', 0, 1, false)
  rango('tts_speed', 0, 10, false, true)
  rango('silence_timeout_s', 0, 86_400, false, true)
  const permitidos = agents(f.allowed_agents)
  if (f.default_agent.trim() && permitidos && !permitidos.includes(f.default_agent.trim()))
    e.default_agent = 'Tiene que estar entre los agentes permitidos.'
  return e
}

function agents(v: string): string[] | null {
  const lista = v
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean)
  return lista.length ? lista : null
}

/** Lo que ha cambiado respecto al cliente, ya con los tipos del gateway (para el PATCH). */
export function diff(c: ClientResponse, f: ClientForm): ClientInput {
  const next: ClientInput = {
    name: f.name.trim(),
    client_type: (f.client_type || null) as ClientInput['client_type'],
    default_agent: f.default_agent.trim() || null,
    allowed_agents: agents(f.allowed_agents),
    tts_voice: f.tts_voice.trim(),
    output_mode: f.output_mode.length ? [...f.output_mode] : null,
    stt_language: f.stt_language.trim(),
    stt_vad_thold: parse(f.stt_vad_thold),
    tts_speed: parse(f.tts_speed),
    silence_timeout_s: parse(f.silence_timeout_s),
    push_enabled: f.push_enabled,
    tool_calls_enabled: f.tool_calls_enabled,
  }
  const out: Record<string, unknown> = {}
  for (const [k, v] of Object.entries(next)) {
    const antes = (c as unknown as Record<string, unknown>)[k]
    if (JSON.stringify(antes ?? null) !== JSON.stringify(v ?? null)) out[k] = v
  }
  // Los scopes van enteros en el PATCH: los que tenía, con o sin `home:control` y `tools:provide`.
  // Si el aparato deja de ser `ha` (o no lo es), el puente y `home:announce` no van: el gateway
  // los rechaza (422) para cualquier otro tipo y, al cambiar de tipo, los suelta él solo.
  const antes = c.scopes ?? []
  const quieren: [string, boolean][] = [[HOME_CONTROL, f.home_control], [TOOLS_PROVIDE, f.tools_provide]]
  if (quieren.some(([s, quiere]) => quiere !== antes.includes(s))) {
    const otros = antes.filter(
      (s) => !quieren.some(([q]) => q === s) && (f.client_type === 'ha' || !HA_ONLY.includes(s)),
    )
    out.scopes = [...otros, ...quieren.filter(([, quiere]) => quiere).map(([s]) => s)]
  }
  return out as ClientInput
}
