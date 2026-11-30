# ZENTRIX Telegram Mini App

The private Mini App entry point is `/miniapp.html` on the existing panel static site.

## Authentication

- Telegram Web Apps SDK supplies `initData`.
- The backend validates the Telegram signature, freshness (10 minutes), and replay guard.
- The backend issues the same secure, HttpOnly panel session cookie used by the existing web panel.
- Access is limited to the configured bot owner and staff with the existing `support` or `staff_view` permissions.
- The Mini App redirects to the existing panel only after successful authentication. No Telegram user ID or role sent by the browser is trusted.

## Deployment and BotFather

1. Deploy the PR to the existing panel static site and backend service.
2. In BotFather, configure the Web App menu button for the bot using the HTTPS URL of the panel site's `/miniapp.html`.
3. Keep the existing `PANEL_ORIGIN` set to the exact panel site's origin and keep `TELEGRAM_BOT_TOKEN` and `PANEL_SESSION_SECRET` configured on the backend.
4. Open the menu button in Telegram to test. Ordinary browser access is intentionally rejected.

The Mini App is private in this first iteration. It does not add a public owner portal or grant group owners access to the director panel.
