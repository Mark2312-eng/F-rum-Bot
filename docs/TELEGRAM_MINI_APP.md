# ZENTRIX Telegram Mini App

The Mini App is a public entry point with a separately protected staff area.

## Public experience

The landing page is available to everyone and links to the public-facing Store, Articles, Support, and Community sections. Public visitors do not need a staff session.

## Staff access

- Telegram Web Apps SDK supplies `initData`.
- The backend validates the Telegram signature, freshness (10 minutes), and replay guard.
- The backend issues the existing secure, HttpOnly panel session only to the configured bot owner or staff with existing panel permissions.
- A staff-panel entry is displayed only after the backend accepts the signed launch data.
- Ordinary users receive no panel session and see only public navigation.
- Staff API routes retain their own server-side permission checks; hiding a navigation item is not considered authorization.

## Deployment and BotFather

1. Deploy the backend and panel static site.
2. Configure the BotFather Web App menu button to the HTTPS URL of the panel site's `/miniapp.html`.
3. Keep `PANEL_ORIGIN` equal to the exact panel site's origin and keep `TELEGRAM_BOT_TOKEN` and `PANEL_SESSION_SECRET` configured on the backend.
4. Open the menu button in Telegram to test both an ordinary account and an authorized staff account.

The public Store and Articles pages now read the PostgreSQL-backed catalogue and published articles. Director-only content management is available in the closed panel. The first release does not process payments or paid orders.
