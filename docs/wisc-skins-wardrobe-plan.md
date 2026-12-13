# Wisc Skins: cloud wardrobe

Status: implemented in the launcher and matching wisc-web API source. The live
service needs database migrations 003_skin_wardrobe.sql and 004_cape_wardrobe.sql followed by API deployment.

## Product behavior

- Wisc accounts can save up to **10 skins in the cloud**. The equipped skin
  counts toward the limit; capes are separate and do not consume skin slots.
- Click a saved skin's model thumbnail to equip it immediately. The thumbnail
  is a keyboard-accessible button; Enter/Space also equips it. No Use skin or
  Apply buttons. The active skin shows a small checkmark; clicking it is a no-op.
- Show saved skins followed by exactly one **+** tile while fewer than ten skins
  are saved. It opens the upload review. Keep a compact N / 10 counter; no
  separate Add skin button and no repeated empty slots.
- Saving a new skin does not change the equipped skin. The upload review offers
  **Save skin** and **Save & use**, with name and model controls.
- At 10/10, no empty-slot plus icons remain. A capacity tooltip explains that
  replacing or deleting a saved skin frees space. Replacement remains available. Identical
  uploads reuse an existing entry rather than consuming another slot.
- A small ellipsis icon opens Rename, Replace PNG, and Delete. Menu actions do
  not bubble into the model's equip action. Delete requires
  confirmation; deleting the equipped entry explicitly warns that the default
  skin will be used. Never silently equip an unrelated entry.
- Capes have a separate collection of up to **10 cloud slots**, with the same
  add, equip, rename, replace, and delete interactions. Equipping a cape preserves
  the active skin. Preserve the Ely.by and offline account experiences.

## Recommended layout: preview + wardrobe

Retain the current artwork, dark frosted surfaces, shared theme accents, page
header, and rounded components. At 1100×650 and above, place a roughly 300px
transparent active-player preview on the left, vertically centered, and a
full-height wardrobe on the right. Only the wardrobe contents scroll; the
preview and account header stay fixed and reachable.

The header shows Skins, account identity, and a refresh icon. The left panel uses the
existing rotatable 3D preview, active name, model, view presets, and cape row.
The right panel shows Wardrobe, a compact N / 10 counter, and a grid of
saved skins with up to five columns where space permits, reducing to three or two at
narrow widths. Saved entries use static full-body model thumbnails; do not run
a 3D renderer for every skin. The model thumbnail itself equips the skin.
Use a theme-accent model area and small checkmark for active state, with neutral card footers, progress while applying, and a single +
tile after the saved entries. Keep names short; move model metadata into tooltips and the
active preview. Refresh, view presets, cape editing, and management use icons
with accessible names and hover/focus tooltips. Keep labels for upload fields,
destructive confirmations, errors, and menu commands where text aids clarity.

The selected design is **Preview + wardrobe**. Keep the large preview freely
rotatable without equipping anything; only saved thumbnail controls activate.

## Interaction and failure states

1. Clicking the single + tile opens the PNG picker. Validate the existing 64×64/64×32 dimensions
   and 128 KiB limit before upload. Review name, model, and preview in a compact
   dialog. Keep user choices on errors so retry does not repeat the picker.
2. Clicking a model thumbnail sends the saved ID. Allow one activation request in flight and show
   pending state on that entry; keep the old preview visible until confirmation.
3. On success update the active badge, preview, avatar, model, active offline
   cache, and wardrobe metadata. Reuse the saved PNG when its checksum matches.
   Read the committed texture listing once after a mutation, reusing cached
   checksummed PNGs rather than re-uploading or downloading unchanged skins.
4. On failure preserve the prior active state and offer Retry. If the cloud
   succeeds but local caching fails, say **Skin changed in your account. Refresh
   to update this PC.** and reconcile from the committed cloud state.
5. Replacing the active entry updates its model and preview after confirmation.
   Renaming never changes the active skin. Clear the active reference atomically
   when deleting it. A running game may need a rejoin or restart to update;
   do not promise immediate updates for other players.

Empty state: default player preview plus one + tile.
Offline: show cached wardrobe and retain the active skin for play,
but disable cloud mutations with Connect to change your cloud wardrobe. Do not
silently queue changes. Account switching invalidates pending UI responses.

## Services and cache

Reuse SkinsPage, SkinPreview, shared GlassPanel/GlassButton controls,
LauncherComboBox, LatestServiceTask/ServiceRunner, image caching, progress, and
notifications. Respect theme settings, reduced motion, keyboard focus, accessible
labels, and existing page lifecycle patterns. Bound thumbnail work and decode
images lazily; retain a single active 3D preview.

Show cached preview and wardrobe immediately. Cache wardrobe metadata separately
with a one-hour successful-check TTL; Refresh bypasses it. Fresh cached views
must not wait for startup session validation. Missing thumbnails load separately
without blocking the main preview. The old active-only timestamp does not prove
the wardrobe is populated.

Store saved PNGs by account, texture ID, and checksum. Retain skin.png as the
active cache used by Minecraft launch and presence. Successful mutations update
or invalidate both metadata caches. Retain revoked-device, banned-account,
expired-session, credential-redaction, and account isolation behavior.

## Backend dependency

Read-only inspection of wisc-web's
supabase/migrations/002_wisc_texture_updates.sql shows that the current
wisc_replace_texture RPC inserts and activates an upload, then deletes other
textures of the same kind. The launcher previously expected uploads to activate
immediately. Migration 003 and the updated API now preserve saved skins and
provide explicit activation; legacy uploads still activate. Both projects were
updated for implementation.

Implemented authenticated contract:

| Operation | Required behavior |
| --- | --- |
| GET /textures | List saved ID, name, model, checksum, URL, active ID, skin limit, and existing cape fields; derive used count from entries |
| POST /wardrobe/skins | Add a named skin without equipping by default, or replace an owned slot with replace_id; the dedicated route fails safely on older servers |
| PATCH /textures/:id | Rename an owned skin without changing the active skin |
| POST /textures/:id/activate | Equip an owned saved skin and return the committed profile and texture metadata |
| DELETE /textures/:id | Remove an owned slot, clear active reference if needed, return committed state |

Enforce the **10-skin limit server-side** under a transaction holding the account
row lock, including concurrent uploads. Never rely solely on a client count.
Validate ownership, PNG bytes, model, and name length. Return a stable
WARDROBE_FULL error with used and limit. Failed operations must not leak stored
objects; remove objects only after a successful database commit and when no
remaining entry references them. Support replacement at capacity atomically.

Preserve current skin IDs, active skin, UUIDs, capes, public texture signatures,
and public-profile behavior. Older-client uploads may still activate immediately
but must stop deleting other saved skins. Keep wardrobe names private to the
owner's listing. Existing accounts start with their current skin occupying one slot.

## Implementation sequence and acceptance

1. Implemented backend migration and atomic add/replace/activate operations in
   wisc-web, reusing atomic deletion. Apply migration 003 before deploying the
   API; deployment is not part of this task.
2. Launcher list and mutation helpers, account-scoped saved-image cache, and
   reconciliation of committed active state.
3. Wisc-only wardrobe layout, upload review, capacity handling, management menu,
   and one-click activation using existing components.
4. Focused regressions for ownership, concurrent quota enforcement, activation
   failure/reconciliation, TTL and manual refresh, and account switching. Targeted
   UI review for 0/1/10 skins, full/offline/error states, themes, keyboard use,
   and 1100×650 plus a larger window.

Done means ten cloud skins survive restarts and device changes; the eleventh add
fails without data loss; and switching an existing skin takes one click without
re-uploading. The Background orbs removal is implemented separately from this plan.
