<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { createRole, deleteRole, updateRole } from '@/api/admin'
import type { RolePermission, RoleRow, UserRow } from '@/api/types'
import { alternar, diferencia, enumerar, intentar, rolDe, type Yo } from '@/lib/roles'
import type { Permission } from '@/stores/session'
import BarraGuardar from './BarraGuardar.vue'
import FgBoton from './FgBoton.vue'
import FgCampo from './FgCampo.vue'
import FgConfirmar from './FgConfirmar.vue'
import ReglasCasa from './ReglasCasa.vue'

// Un rol y sus permisos (sin `rol`, uno nuevo que parte de `de`).
const props = defineProps<{ yo: Yo; rol?: RoleRow; de?: RoleRow; gente: UserRow[] }>()
const sucio = defineModel<boolean>('sucio', { required: true })
const emit = defineEmits<{
  guardado: [id: string]
  cambiado: []
  borrado: []
  descartar: []
  copiar: [id: string]
  persona: [id: string, rol?: string]
}>()

const antes = props.rol
const mios = (ids: Permission[]) => ids.filter(props.yo.tiene)
const nombre = ref(antes?.name ?? (props.de ? `${props.de.name} (copia)` : ''))
const permisos = ref<Permission[]>(antes ? [...antes.permissions] : mios(props.de?.permissions ?? props.yo.rol('member')?.permissions ?? []))
const partir = ref(props.de?.id ?? 'member')
const ocupado = ref(false)

const yo = computed(() => props.gente.find((u) => u.id === props.yo.id))
const edita = computed(() => (props.rol ? props.yo.editaRol(props.rol, yo.value && rolDe(yo.value)) : props.yo.tiene('roles')))
const quien = computed(() => props.gente.filter((u) => props.rol && rolDe(u) === props.rol.id))
const otros = computed(() => props.gente.filter((u) => props.rol && rolDe(u) !== props.rol.id && props.yo.quita(u)))
const dable = computed(() => props.rol && props.rol.id !== 'owner' && props.yo.tiene('roles') && props.yo.daRoles().includes(props.rol))
const grupos = computed(() => {
  const out = new Map<string, RolePermission[]>()
  for (const p of props.yo.datos.permissions) out.set(p.group, [...(out.get(p.group) ?? []), p])
  return [...out]
})
const etiqueta = (id: Permission) => props.yo.datos.permissions.find((p) => p.id === id)?.label
const bloqueo = (p: RolePermission) =>
  edita.value && !props.yo.tiene(p.id) ? 'Tú no lo tienes: no lo puedes dar'
    : p.requires && !permisos.value.includes(p.requires) ? `Necesita «${etiqueta(p.requires)}»` : ''

const delta = computed(() => (antes ? diferencia(antes.permissions, permisos.value, props.yo.datos.permissions) : ''))
const cambiaNombre = computed(() => nombre.value.trim() !== (antes?.name ?? ''))
const hayCambios = computed(() => !antes || delta.value !== '' || cambiaNombre.value)
watch(hayCambios, (si) => (sucio.value = si && Boolean(antes || nombre.value)), { immediate: true })
const aviso = computed(() => {
  if (!nombre.value.trim()) return 'Falta ponerle un nombre.'
  if (!antes) return `Después podrás pasar personas a «${nombre.value.trim()}».`
  if (!delta.value) return 'Cambios sin guardar.'
  return `${quien.value.length ? `Afecta a ${enumerar(quien.value.map((u) => u.display_name))}` : 'No lo tiene nadie todavía'}. ${delta.value}`
})

async function guardar(): Promise<void> {
  let id = antes?.id
  const mandar = async () => {
    if (!antes) id = (await createRole({ name: nombre.value.trim(), permissions: permisos.value })).id
    else await updateRole(antes.id, { ...(delta.value ? { permissions: permisos.value } : {}), ...(cambiaNombre.value ? { name: nombre.value.trim() } : {}) })
  }
  if (await intentar(ocupado, mandar, antes ? 'Rol guardado' : `Rol «${nombre.value.trim()}» creado`)) emit('guardado', id!)
}
const pide = ref(false)
async function quitar(): Promise<void> {
  pide.value = false
  const r = antes!
  if (!(await intentar(ocupado, () => deleteRole(r.id), r.builtin ? `«${r.name}» vuelve a estar como venía` : `Rol «${r.name}» borrado`))) return
  if (r.builtin) emit('guardado', r.id)
  else emit('borrado')
}
</script>

<template>
  <div class="ficha">
    <div>
      <h2 class="nombre" tabindex="-1">{{ rol ? rol.name : 'Crear un rol' }}</h2>
      <p v-if="rol" class="fg-meta">
        {{ rol.id === 'owner' ? 'De serie. Puede con todo y no se cambia.' : rol.adjusted ? 'De serie, ajustado.' : rol.builtin ? 'De serie. Se puede ajustar y volver a como venía.' : 'Un rol propio de este Fogar.' }}
        <template v-if="rol.id !== 'owner' && !edita">{{ yo && rolDe(yo) === rol.id ? 'Es el tuyo: lo cambia otra persona.' : 'No lo puedes cambiar tú.' }}</template>
      </p>
    </div>

    <FgCampo v-if="!rol || (!rol.builtin && edita)" v-model="nombre" etiqueta="Nombre del rol" />
    <label v-if="!rol" class="campo">
      Partir de
      <select v-model="partir" @change="permisos = mios(props.yo.rol(partir)?.permissions ?? [])">
        <option v-for="r in props.yo.datos.roles" :key="r.id" :value="r.id">{{ r.name }}</option>
      </select>
    </label>

    <section v-if="rol">
      <h3>Quién lo tiene</h3>
      <ul v-if="quien.length">
        <li v-for="u in quien" :key="u.id">
          <span>{{ u.display_name }}</span>
          <FgBoton tam="sm" :aria-label="`Abrir a ${u.display_name}`" @click="emit('persona', u.id)">Abrir</FgBoton>
        </li>
      </ul>
      <p v-else class="fg-meta">Nadie todavía.</p>
      <label v-if="dable && otros.length" class="campo">
        Pasar a alguien a este rol
        <select data-testid="pasar" @change="emit('persona', ($event.target as HTMLSelectElement).value, rol.id)">
          <option value="">Elige a una persona</option>
          <option v-for="u in otros" :key="u.id" :value="u.id">{{ u.display_name }} · ahora {{ props.yo.rol(rolDe(u))?.name }}</option>
        </select>
      </label>
    </section>

    <section v-for="[grupo, ps] in grupos" :key="grupo">
      <h3>{{ grupo }}</h3>
      <div>
        <label v-for="p in ps" :key="p.id" class="permiso" :class="{ fijo: !edita || bloqueo(p) }">
          <span>{{ p.label }}<small v-if="bloqueo(p) || p.hint">{{ bloqueo(p) || p.hint }}</small></span>
          <input
            type="checkbox"
            role="switch"
            :data-permiso="p.id"
            :checked="permisos.includes(p.id)"
            :disabled="!edita || bloqueo(p) !== ''"
            @change="permisos = alternar(permisos, p.id, ($event.target as HTMLInputElement).checked, props.yo.datos.permissions)"
          />
        </label>
      </div>
    </section>

    <ReglasCasa v-if="rol && rol.id !== 'owner' && props.yo.tiene('roles')" :yo="props.yo" :rol="rol" :edita="edita" />

    <section v-if="rol && props.yo.tiene('roles')">
      <h3>Este rol</h3>
      <div class="fila">
        <FgBoton tam="sm" @click="emit('copiar', rol.id)">Hacer una copia</FgBoton>
        <FgBoton v-if="edita && rol.adjusted" tam="sm" :disabled="ocupado" @click="pide = true">Volver a como venía</FgBoton>
        <FgBoton v-if="edita && !rol.builtin" tam="sm" :disabled="ocupado || quien.length > 0" @click="pide = true">Borrar rol</FgBoton>
      </div>
      <p v-if="edita && !rol.builtin && quien.length" class="fg-meta">Para borrarlo, pasa antes a {{ enumerar(quien.map((u) => u.display_name)) }} a otro rol.</p>
    </section>

    <BarraGuardar v-if="hayCambios" :aceptar="rol ? 'Guardar' : 'Crear rol'" :ocupado="ocupado" :falta="!nombre.trim()" @guardar="guardar" @descartar="emit('descartar')">{{ aviso }}</BarraGuardar>

    <FgConfirmar v-if="pide" :titulo="antes?.builtin ? `¿Dejar «${antes.name}» como venía?` : `¿Borrar el rol «${antes?.name}»?`" :aceptar="antes?.builtin ? 'Dejarlo como venía' : 'Borrar rol'" @aceptar="quitar" @cancelar="pide = false">
      {{ antes?.builtin ? 'Quien lo tiene vuelve a poder lo de siempre. Se pierden tus ajustes.' : 'No lo tiene nadie. No se puede deshacer.' }}
    </FgConfirmar>
  </div>
</template>

<style scoped src="./ficha.css"></style>
