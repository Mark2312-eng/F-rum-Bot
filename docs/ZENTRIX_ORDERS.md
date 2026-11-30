# ZENTRIX Store Order Requests

## Public flow

A visitor can open an active catalogue item and submit a request with:
- Telegram username (required)
- Optional note (maximum 1,000 characters)

The order form clearly states that the site does not accept payments. A successful request receives a numeric reference and is stored with a product-title snapshot.

The public endpoint accepts POST requests only from the configured `PUBLIC_SITE_ORIGIN`. It checks that the selected product is still active and limits each Telegram username to three requests in a 15-minute window. The username is self-reported and is not proof of account ownership.

## Director panel

The director-only **Заявки** section lists:
- order reference and product
- Telegram contact link
- optional note
- creation time
- processing status

Statuses: `new`, `processing`, `completed`, `cancelled`.

All order-list and status-update endpoints require the signed panel session, exact configured `PANEL_ORIGIN`, and the configured `OWNER_TELEGRAM_ID`. No client-supplied role or user ID is trusted.

## Privacy and scope

Only the Telegram username and optional request note are stored to process the request. No phone number, payment data, or card information is collected. Requests should be handled only for the stated purpose.

This feature is a request queue, not checkout. It does not charge users, create paid orders, or deliver digital goods.
