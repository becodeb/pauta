# Borrador del formulario de auditoría (Content Posting API, Direct Post)

**No enviar todavía.** TikTok no publica la lista de campos del formulario de auditoría: solo se ve dentro del portal de desarrolladores, en la página de la Content Posting API de la app. Lo que sí está documentado:

- La auditoría se pide desde esa página (https://developers.tiktok.com/doc/content-posting-api-get-started).
- El formulario pide **estimaciones de uso**: con ellas TikTok fija el tope diario de creadores activos (https://developers.tiktok.com/doc/content-sharing-guidelines, sección «Audit and Access»).
- La revisión general de apps pide descripción de la app, explicación por producto y scope, URL del sitio, Términos, Privacidad y de 1 a 5 videos demo de hasta 50 MB (https://developers.tiktok.com/doc/app-review-guidelines).

Las respuestas de abajo están armadas para esos campos probables. Van en inglés porque el formulario es en inglés. Todo lo que dicen está verificado contra el código y la producción al 2026-12-25.

---

## Campos del formulario vistos en el portal (pasos 1 y 2)

### Step 1 — About you

- **Full name (optional):** leave empty, or Becode's legal name if he prefers to give it. Not filled in here on purpose.
- **Organization name:** becode
- **Organization website:** https://becode.com.ar
- **What does your organization do in relation to TikTok?**
  > becode is a small studio in Argentina that makes tools for teachers and short educational videos. We publish those videos on our own TikTok account, and we built Pauta, a free, open-source web app (MIT license, https://github.com/becodeb/pauta) that lets any TikTok creator sign in with their own account and post or schedule their own videos.
- **Contact e-mail on TikTok (optional):** leave empty unless Becode wants to give one.

### Step 2 — About the app

- **App ID:** copy it from the app's page in the developer portal. It is not the client key and does not appear in the code or in Coolify. For reference, the production client key (public: it shows in the sign-in URL) is `aw2f1cndrgz6g01a`. The `sb…` key in Coolify belongs to the preview/sandbox environment.
- **What is the goal of your app, and how does the Content Posting API help?**
  > Pauta lets TikTok creators post and schedule their own videos from a web browser. The creator signs in with TikTok, uploads a video, writes the caption, chooses the privacy level and interaction settings with no defaults, and confirms the post. They can post it now or pick a date and time. The Content Posting API (Direct Post) is what sends the video to the creator's account at that moment. Before every post Pauta queries creator_info and re-checks the creator's options, and afterwards it polls the post status so the creator can see when the video is live. Without the API, creators would have to be at their phone at the exact time they want to post.
- **How many users post per day?** **Less than 100.** Real figure today: one account, our own studio's, which schedules about 2 videos a day. None of them has gone out publicly yet, because the app is unaudited. 7 accounts have been created since launch, most of them tests.

## Respuestas (solo lo que hoy es cierto)

**App name:** Pauta

**Website URL:** https://pauta.becode.com.ar

**Terms of Service:** https://pauta.becode.com.ar/terms (Spanish alias /terminos). Linked in the footer of every page and on the sign-in screen.

**Privacy Policy:** https://pauta.becode.com.ar/privacy (Spanish alias /privacidad). Linked in the footer of every page and on the sign-in screen.

**Support contact:** the e-mail address shown in the site footer.

**Client key (production, public):** `aw2f1cndrgz6g01a`. The App ID is on the portal.

**Source code:** https://github.com/becodeb/pauta (public, MIT license).

**App description:**
> Pauta is a free, open-source web app for TikTok creators. A creator signs in with their own TikTok account (Login Kit), uploads their own video, writes the caption, picks the privacy level and interaction settings, and either posts it now or schedules it for a date and time. Nothing is sent to TikTok until the creator presses the post or schedule button. At the scheduled time Pauta sends the video with the Content Posting API (Direct Post) and shows the post status until TikTok finishes processing it. Creators can export or delete all their data from the "My data" page. Uploaded videos are deleted automatically after a retention period (7 days by default).

**Products and scopes:**
- *Login Kit — `user.info.basic`*: identifies the creator (open_id, display name, avatar) to create their Pauta account and show who is posting.
- *Content Posting API — `video.publish`*: Direct Post of the creator's own videos, now or at the time they scheduled. Before every post Pauta calls `creator_info/query/` and re-checks privacy options, interaction settings and maximum video duration.
- *`video.upload`*: requested today but **not used by the main version**. Remove it before submitting, or describe it only if inbox mode is deployed (see the next section).

**How users get access:** open sign-up. Anyone with a TikTok account can sign in with TikTok; there is no allow-list or invitation. There is no paid tier.

**Required UX (Content Sharing Guidelines) — how Pauta implements it:**
- Fresh `creator_info` on every posting page. If the creator cannot post right now, Pauta shows TikTok's reason and asks them to try again later.
- The creator's nickname and avatar are shown as "Posting to …".
- Video preview before posting. The caption is editable.
- Privacy is a choice among `privacy_level_options` **with no default**. The post button stays disabled until a privacy level is picked.
- Comment, Duet and Stitch are unchecked by default, and greyed out when the creator disabled them in TikTok.
- Videos longer than `max_video_post_duration_sec` are rejected before posting.
- Commercial content disclosure is off by default. When it is on:
  - "Your brand" and "Branded content" appear, with TikTok's labels ("Promotional content" / "Paid partnership").
  - At least one of them is required.
  - Branded content disables "Only me" and shows TikTok's tooltip text.
- The declaration shown before the button is TikTok's Music Usage Confirmation, or Branded Content Policy + Music Usage Confirmation when branded content is selected, with links.
- A notice that processing may take a few minutes before the video appears on the profile.
- Explicit consent: media is sent only after the creator presses the button. A scheduled post is sent at the chosen time with the settings the creator confirmed.
- No watermarks, logos or added promotional text.
- Post status is tracked by polling `post/publish/status/fetch/`.

**Current usage (honest numbers):**
- Accounts created since launch: 7, by the highest user id in production. Most are test sign-ins.
- Recent activity: one active account in the last days, be/code, the account of the developer's own studio. That account schedules about 2 posts per day.
- Estimated daily active creators after the audit: **1–5**.
- Estimated posts per day: **2–10**.

**Who built it:** Becode (be/code), a small studio in Argentina, which also uses Pauta for its own account.

---

## Depende de que Becode abra Pauta al público

TikTok aclara que la app tiene que servir a creadores auténticos que publican para una audiencia amplia. **No acepta una herramienta interna para manejar cuentas propias** (Content Sharing Guidelines, «Intended use»; app review: «Apps must not be for private or personal use»). Hoy Pauta está abierta técnicamente, pero en la práctica la usa una sola cuenta, la nuestra. Las respuestas de arriba no lo esconden, y por eso la auditoría tiene una chance real de rechazo.

Recién si Becode decide ofrecer Pauta de verdad a otros creadores se podría hacer o afirmar esto:

1. **Anunciarla y que haya usuarios reales:** una página o post que invite a creadores a usarla, y algunos creadores de afuera publicando con ella. Ahí sí se puede escribir «used by N creators outside our studio».
2. **Sacar lo hecho a medida para be/code de lo que vea el revisor:**
   - `ONE_TAP_USERS` vacío (botón único y Comentarios tildados no cumplen).
   - `NO_VIDEO_LIMIT_USERS`.
   - La API de borradores con token, o al menos explicarla como función para cualquier usuario: hoy cualquier usuario puede crear su token en «My data», así que eso ya es cierto.
3. **Soporte con nombre propio:** una dirección tipo soporte@becode.com.ar y un tiempo de respuesta escrito en los Términos.
4. **Estimaciones de uso más altas** (por ejemplo 20–100 creadores por día), pero solo si hay un plan real para conseguirlos. Si se infla el número y no se cumple, no gana nada; si se infla y sí se usa, el tope de creadores sube.
5. **Textos de la landing:** hoy ya describen a Pauta como herramienta para creadores en general. No hace falta cambiarlos, pero sí revisar que no mencionen a be/code como único caso.
6. **Grabar el demo** (`guion-demo.md`) con una cuenta de prueba que no sea la de be/code, después de desplegar la pantalla que cumple (`feat/compliant-approve`).

Si Becode no quiere abrirla, lo más probable es que la auditoría no pase. Para la cuenta de be/code alcanza el modo bandeja de la cola: subida al inbox de TikTok más el aviso «Subí ahora».
