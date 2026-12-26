# Sincronización obligatoria con Obsidian (ciclo de vida de issues y PRs)

El estado del trabajo de este repo vive en **dos sitios que deben coincidir**: GitHub (issues, PRs, milestones, releases) y el vault de Obsidian del equipo, en la carpeta del gateway (con su ficha, su roadmap y las carpetas `Fases/`, `Issues/`, `Decisiones/`, `Notas/`). La carpeta, el prefijo de sus notas y la ficha conservan el nombre anterior hasta la fase 3 de la migración a Fogar: la nota del gateway en `IA y reglas/Migración Fogar/Repos/` los enlaza. Abajo, `<P>` es ese prefijo y «la ficha», la ficha del repo. Obsidian no es opcional ni un volcado de una sola vez: **cada cambio de estado de una issue o PR exige contrastar y actualizar los dos**, y **antes de trabajar** hay que leer también Obsidian, no solo GitHub.

Se usa el MCP `obsidian` (requiere Obsidian abierto). Antes de escribir, lee `CLAUDE.md` y `IA y reglas/Guia-MCP-Obsidian.md` del vault (sección «Dar de alta un repo de código»). Edita con `vault_patch` y no sobrescribas con `vault_write` sin leer antes; nunca borres notas (se mueven a `Archivo/` con `status: archivada`).

| Momento | Qué hacer en Obsidian (además de GitHub) |
|---|---|
| **Antes de empezar** una issue | Lee `<P>-<n> …`, `<P> Roadmap`, la fase y las decisiones relacionadas. Contrasta con `gh issue view <n>`: estado, labels, milestone. Si no coinciden, corrige la nota o avisa al usuario antes de seguir. Si la issue no tiene nota, créala. |
| **Se crea una issue nueva** | Crea `Issues/<P>-<n> Título.md` con las propiedades fijas: `repo`, `number`, `url`, `status`, `labels`, `phase`, `synced`, más `type: issue`, `area: producto`, `priority`, `project` (el mismo que las demás notas del repo), `created`, `tags`. Añádela a la tabla de `<P> Roadmap` (en «Sin fase» si no tiene milestone). |
| **Se empieza a trabajar** en ella | `status: en-curso`, `synced` a hoy; anota la rama. |
| **Se abre la PR** | Anota en la nota de la issue el número y la URL de la PR y su alcance. Si la PR cierra varias issues, actualiza todas. |
| **Cambia el alcance o aparece trabajo derivado** | Actualiza la nota; cada issue de seguimiento nueva sigue la fila «Se crea una issue nueva». Una decisión de diseño va a `Decisiones/<P> Decisión - Tema.md`. |
| **La PR se mergea / la issue se cierra** | `status: hecho` (o muévela a `Archivo/` con `status: archivada`), `synced`; quita o marca la fila en `<P> Roadmap`; si cierra una fase, actualiza `Fases/<P> Fase N …` (`status`, `end`, `release`) y la tabla del roadmap. |
| **Sale una release** | Añade la línea en `Notas/<P> Changelog.md` y actualiza `version` y `synced` en la ficha. |
| **Al terminar la sesión** | Una línea en `Actividad IA` de `Diario/Diarias/YYYY-MM-DD.md`, con enlaces a las notas tocadas. |

Reglas de contraste:

- Si GitHub y Obsidian discrepan en el **estado**, manda GitHub (verifícalo con `gh`), y se corrige Obsidian. La **información de contexto** (decisiones, avances por subfase, notas) la conserva Obsidian: léela antes de decidir.
- No se da una issue o PR por cerrada del todo mientras Obsidian siga mostrando otro estado. Si Obsidian está cerrado o el MCP falla, **no reintentes en bucle**: dilo al usuario y deja constancia explícita en la PR o en la respuesta de que Obsidian queda sin sincronizar.
- Nada de claves, tokens ni transcripts en Obsidian (aplican las reglas de higiene de logs de «Hard invariants»).
