# Integrations: from built to live

Everything below is built and tested against stand-ins. None of it has been used with a real account
yet, so each one ends with a test to do once.

See what this server still needs, and every address to paste, at any time:

```
cd backend && uv run python -m janus_api.plugins.setup
```

It prints the names of missing settings, never a value. Put the keys in the server's environment
(`backend/.env`, or `deploy/.env` in production) and restart the API and the worker.

## Ready now: a company connects these itself in Business → Plugins

| Plugin | What to do | Test |
|---|---|---|
| Slack | Paste an Incoming Webhook address | A hello appears in the channel; add a lead |
| Microsoft Teams | Paste a Workflows webhook address | The same |
| WooCommerce | Paste Janus's URL and secret in a webhook | Place an order; a lead appears |
| Shopify | Paste Janus's URL, then Shopify's signing key in Janus | Place a real order. If nothing arrives, check the key first: where Shopify shows it is from its help pages, not tried on a real store |
| Razorpay | Paste Janus's URL and secret; event `payment.captured` | Pay a small amount with the invoice number in the notes |
| Cashfree | Paste Janus's URL, then the client secret in Janus | The same, with the invoice number as the order id |

Test payments in a test company: a gateway's test mode looks the same as real money to Janus.

These need the server at a public https address, because the provider calls it.

## Meta: Facebook lead forms, Messenger, Instagram, WhatsApp

One Meta app does all four. Only the owner of the Meta business can do these steps.

1. At developers.facebook.com create a **Business** app and link it to a verified business portfolio
   (Business verification asks for company documents).
2. Add the products **Facebook Login for Business**, **Webhooks**, **Messenger**, **Instagram** and
   **WhatsApp**.
3. App settings → Basic: copy the app id and secret to `JANUS_META_APP_ID` and
   `JANUS_META_APP_SECRET`. Invent a long random `JANUS_META_WEBHOOK_VERIFY_TOKEN`.
4. Facebook Login for Business → Configurations: make three and copy their ids. The setup command
   lists the permissions each must ask for.
   - Lead forms → `JANUS_META_LOGIN_CONFIG_ID`
   - Messenger and Instagram → `JANUS_META_MESSAGING_CONFIG_ID`
   - WhatsApp Embedded Signup → `JANUS_META_ES_CONFIG_ID`
5. Paste the redirect, deauthorize and data deletion addresses the setup command prints.
6. Webhooks: run the setup command with `--register` for the Page. Instagram and WhatsApp can only be
   set in the App Dashboard; the command prints the address and fields. For WhatsApp tick every
   field it lists: `account_update` tells Janus when a customer disconnects, and `history` and
   `smb_app_state_sync` bring the past chats of a number that stays on the phone.
7. **Test before review**: people with a role on the app (admin, developer, tester) can connect their
   own Page, Instagram account and number straight away.
   - Lead form: use Meta's Lead Ads Testing Tool; the lead appears in the CRM.
   - Messenger, Instagram, WhatsApp: write from another account; reply from Janus → Inbox.
8. App Review: ask for advanced access to those permissions, with a screen recording of step 7. Until
   Meta approves, customers of Janus cannot connect their own accounts.

## Google, Microsoft, Typeform, Zoho, HubSpot

Create an app at each provider, paste the redirect address the setup command prints, and set its keys.

- Google Sheets and Forms: OAuth web client, Sheets API and Picker API on, a browser API key and the
  project number.
- Gmail and Google Calendar stay "waiting" until Google has verified the app. Then set
  `JANUS_GMAIL_APPROVED` / `JANUS_GOOGLE_CALENDAR_APPROVED` to `true`.
- Microsoft: a multi-tenant app; other companies can sign in once the publisher is verified.

## Still "Later"

Tally, Zoho Books, bank statement import, Amazon Seller and LinkedIn lead forms are not built. Tally
needs a program on the customer's computer; Amazon and LinkedIn need partner approval first.
