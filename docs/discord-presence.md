# Discord Rich Presence

Wisc uses Discord application `1559999125200568320`. Presence is enabled
by default and can be turned off in **Options > Launcher > Discord Presence**.
Additional toggles in **Options > Launcher** control whether your player skin
portrait, version/loader/mod details, and the **Get Wisc Launcher** profile
button are shown. The Discord desktop app must be running and allow activity
sharing.

Presence shows the current launcher page, selected profile summary on Home,
installation or launch preparation, and **Playing Minecraft** with the actual
Minecraft version, mod loader (including its version), and enabled mod count.
Starting Minecraft resets the elapsed timer. Game activity takes priority over
navigation; exiting Minecraft restores the current launcher page. A small
player face appears beside the launcher logo, with the player's name on hover.
Account credentials, custom profile names, and game paths are not included.

The portrait comes from the active account's skin, including its hat layer:
- **Ely.by** accounts use the synced Ely.by skin.
- **Microsoft** accounts use the player's Mojang skin (or selected custom skin).
- **Offline** accounts use the launcher's default Steve portrait so private
  offline cosmetics stay local.

It refreshes automatically when accounts are switched or skins are updated,
while a running game retains the launched player's face.

Updates are event-driven: game phase changes dispatch within 1 second, while
rapid page navigation is coalesced every 4 seconds. Discord can be opened
after the launcher; failed connections retry with fast exponential backoff
(3s, 5s, 10s, 15s). An idle connection is checked every 30 seconds so
restarting Discord reconnects automatically. Missing Discord or its optional
Python dependency does not interrupt launching.

Use **Hide Launcher** or **Keep Launcher Open** to retain presence during play.
**Close Launcher** closes the connection and clears presence. Turning off the
setting also clears it immediately, without waiting for an update interval.

## Application configuration

The public application ID lives in `wisc/services/discord_presence.py`. To test another
application without changing the source, set `WISC_DISCORD_APPLICATION_ID` before
starting the launcher. No bot token, OAuth login, or client secret is required.
The activity name comes from the application's name in the
[Discord Developer Portal](https://discord.com/developers/applications).

The large image uses the project's existing logo URL. To use an uploaded Discord
asset instead, upload `.assets/icons/wisc.png` under the application's Rich
Presence assets and set `DISCORD_LOGO` to its asset key.

The launcher uploads only the 64x64 face thumbnail to Catbox, then Discord fetches
and proxies its public image URL. Each distinct face is uploaded once; the URL is
cached in `discord_portraits.json` in the launcher data folder. The full skin
file and account credentials stay local. Uploads happen in the background while
Discord presence is enabled and connected, retry with backoff (15s, 60s, 300s)
on failure, and automatically invalidate stale cached URLs if rejected by Discord.
