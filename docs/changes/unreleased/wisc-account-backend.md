### Added

- Core Wisc Account support (`wisc` account type) with native credential vault storage, multi-device session metadata, offline profile caching, and launch-time session fallback.
- Add a Wisc account from Settings → Accounts with a password or Google. Create an account with live username availability, request a password reset, or cancel browser sign-in from the launcher.
- Manage your Wisc profile and skin model, sign out PCs, or permanently delete your account from Settings → Accounts.
- Sync the active Wisc profile at startup. Home and the title bar use the account’s cached skin or its selected default, and the launcher flags remote sign-outs and suspensions.

### Security

- Store Wisc Account access and refresh tokens exclusively in native credential storage and redact them from game logs.

### Fixed

- Continue with Google uses the official Wisc website to resume a browser session or go straight to Google sign-in.
- Restore the saved Wisc session status from the native credential vault after restarting the launcher, instead of showing a false “Needs sign-in” state.
- Stay signed in to your Wisc account after closing and reopening the launcher, so Skins and other account features no longer ask you to sign in each time. Long sessions are now split across several Windows Credential Manager entries instead of being kept in memory only.
