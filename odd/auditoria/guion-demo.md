# Guion del video demo para la auditoría de Direct Post

Para grabar **después** de desplegar la pantalla que cumple las guías (rama `feat/compliant-approve` y `ONE_TAP_USERS` vacío en Coolify). Hasta entonces la pantalla de Aprobar de be/code muestra el botón único, que no cumple.

## Antes de grabar

- Cuenta de TikTok **de prueba**, no la de be/code. Si la app todavía no está auditada, TikTok pide que esa cuenta sea **privada** y solo deja publicar en «Solo yo»: está bien, el demo muestra el flujo igual.
- Si la app está en modo sandbox en el portal, la cuenta tiene que estar agregada como usuario de prueba del sandbox.
- Un video corto propio (5–15 s, vertical, sin música con derechos), por ejemplo `demo.mp4`.
- Navegador de escritorio en ventana limpia (sin pestañas ni marcadores personales), zoom 100 %, idioma de Pauta en **English** (link «English» arriba), así el revisor lee todo.
- Grabación de pantalla con el puntero visible. Sin voz: el texto en pantalla alcanza. Si se agrega voz, en inglés.

## Duración y forma

- **2:30 a 3:30 minutos**, una sola toma continua si se puede (los revisores desconfían de cortes en el medio del flujo). Si hay cortes, que sea solo para saltar esperas, con un cartel «(waiting for TikTok to process)».
- Resolución 1080p. Formato MP4.

## Tomas

| # | Tiempo | Qué se ve | Cartel en pantalla (inglés) |
|---|---|---|---|
| 1 | 0:00–0:10 | La barra de direcciones con `https://pauta.becode.com.ar` y la página de inicio | «Pauta — web app for TikTok creators to publish and schedule their own videos» |
| 2 | 0:10–0:20 | Scroll corto por la página de inicio hasta el pie, mostrando **Terms** y **Privacy** visibles sin abrir menús | «Terms and Privacy Policy are linked on every page» |
| 3 | 0:20–0:40 | Clic en **Sign in with TikTok** → pantalla oficial de autorización de TikTok con los permisos pedidos (hoy `user.info.basic`, `video.upload`, `video.publish`; ver nota abajo) → autorizar → vuelve a Pauta logueado | «Login Kit: the creator authorizes Pauta with their own TikTok account» |
| 4 | 0:40–0:55 | **My videos** (Mis videos): subir `demo.mp4` | «The creator uploads their own video» |
| 5 | 0:55–1:20 | Pantalla de publicación. Señalar con el puntero, en este orden: **apodo y foto** de la cuenta de destino («Posting to …»); la **vista previa** del video (darle play un segundo); el **título editable** (escribir algo, por ejemplo «My demo video #test») | «Creator info from query_creator_info: nickname and avatar» · «Preview of the exact video» · «Editable caption» |
| 6 | 1:20–1:40 | El selector de **privacidad sin valor elegido**. Abrirlo y mostrar que las opciones son las que devuelve TikTok para esa cuenta. Elegir una (con cuenta no auditada, «Only me») | «Privacy has no default; options come from creator_info» |
| 7 | 1:40–1:55 | **Comments / Duet / Stitch** sin tildar; mostrar que si la cuenta los tiene desactivados aparecen en gris. Tildar Comments a mano | «Interaction settings are unchecked by default and greyed out when disabled for the creator» |
| 8 | 1:55–2:15 | **Contenido comercial**: el interruptor apagado; encenderlo, mostrar las opciones «Your brand» / «Branded content» y el texto de declaración que cambia; mostrar que con «Branded content» no deja elegir «Only me»; apagarlo de nuevo | «Commercial content disclosure is off by default» |
| 9 | 2:15–2:30 | Debajo, antes del botón: la **declaración de uso de música** con su link, y el **aviso de que el video puede tardar unos minutos** en procesarse. Tildar a mano la casilla de consentimiento (sin ella el botón sigue apagado) | «Music usage confirmation shown before the post button» · «Processing-time notice» |
| 10 | 2:30–2:45 | Elegir **fecha y hora** para programar (unos minutos más tarde) y tocar el botón de publicar/programar. Mostrar el mensaje de confirmación | «Explicit consent: nothing is sent until the creator presses the button» |
| 11 | 2:45–3:10 | La página del post: estado programado → (corte de espera) → publicando → publicado | «Status page: the post is sent at the chosen time» |
| 12 | 3:10–3:25 | Abrir TikTok (app o web) con la cuenta de prueba y mostrar el video publicado con el título elegido | «Result on TikTok» |
| 13 | 3:25–3:35 | Volver a Pauta → **My data** (Mis datos): mostrar **Export** y **Delete account** | «Creators can export or delete their data at any time» |

## Cuidado

- **Permisos:** las reglas de revisión piden demostrar cada scope pedido y sacar los que no se usan. Pauta en `main` pide `video.upload` pero no lo usa (solo lo usaría el modo bandeja de la rama `feat/inbox-mode`). Antes de grabar, o se saca `video.upload` de `SCOPES` en `pauta/tiktok.py`, o se agrega al demo una toma mostrando su uso.
- **Límite de 50 MB** por video demo y hasta 5 videos: si el de 3:30 pesa más, partirlo en dos (login y subida / publicación y resultado).
- El dominio que se ve en el video tiene que ser el mismo que la URL cargada en el portal.
- No mostrar ni la pantalla de Aprobar con borradores de be/code ni la API con token: el revisor tiene que ver el flujo de un creador cualquiera.
- Que en ningún momento haya una privacidad o un interruptor ya elegidos que el usuario no tocó.
- Si TikTok rechaza la publicación por la cuenta no privada, rehacer con la cuenta privada: un error en el video demo suele terminar en rechazo.
- Antes de grabar, repasar la lista de puntos obligatorios del informe de la auditoría (`borrador-formulario.md`) contra la versión vigente de las Content Sharing Guidelines.
