# Optional Telegram draft previews

Use the exported JavaScript functions with an authorized messaging client.
Call `nativeDraftEnabled` first. Only a private answer with partial streaming and
an explicit opt-in should reach `createNativeDraftPreview`.

A draft is ephemeral. The caller still owns final delivery, authorization,
pagination, retries and receipts. If a preview fails, use the ordinary message
path for the rest of the stream. Each new generation gets a fresh draft ID.

Run `node --test deploy/openclaw-native-drafts.test.mjs` for a local test with
a fake API. The module does not install patches or require a running bot.
