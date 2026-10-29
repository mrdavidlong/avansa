# Company home page at avansa.ai (brief, 2026-10-20)

The decision and its reasons live in the assistant repo:
`avansa-assistant/docs/plans/domains.md`. This file is the build brief for
the `avansa` repo, where `avansa.ai` is served from (`web/landing/`, Vercel
project `avansa`, deploys on push to `main`).

## Goal

Turn `avansa.ai/` into a company page for Avansa's two products, with the
Personal AI Assistant first and bigger, and move today's front office
landing page to `avansa.ai/business`. It should look polished: this is what
YC reviewers and investors see when they type the company name.

## What to build

1. **Move, don't rewrite, the front office page.** Copy
   `web/landing/index.html` to `web/landing/business.html` unchanged
   (`cleanUrls` serves it at `/business`). Then drop its promo bar (the
   company page now does that job) and point its logo at `/`. Keep
   everything else: demos, demo sites, pricing, founder, apply form, the
   `app.avansa.ai` sign-in link.
2. **New `web/landing/index.html`: the company page.**
   - Hero: one line on what Avansa is (AI assistants that do the work, not
     just talk about it) and the two products below it.
   - **Personal AI Assistant card, first and bigger:** text it an errand and
     it calls the business for you. Show a short sample text thread as the
     picture (Jennie: "Table for 4 at Olive Garden Sat 7pm?" → "Booked:
     Olive Garden, Sat 7:00pm, 4 people. Confirmation #4821."). Button:
     "Try it free →" to `https://my.avansa.ai`.
   - **Avansa for Business card:** AI answers your business's calls, books
     appointments and supports customers, 24/7. Button: "Learn more →" to
     `/business`.
   - Footer: Privacy (`/privacy`), Terms (`/terms`), `support@avansa.ai`,
     unchanged links.
   - `<title>`: "Avansa: AI assistants that do the work". Update the meta
     description and Open Graph tags to match.
3. **Look and feel.** Reuse the existing design tokens already shared by
   both sites (Inter, `--brand: #143d92`, `--text: #0b1a36`, the soft blue
   and line colors) and the logo `avansa-icon.svg`, so `avansa.ai`,
   `/business` and `my.avansa.ai` read as one company. Generous white
   space, real copy (no lorem ipsum or made-up stats or logos), one clear
   button per card. Write copy only from what the products do today.
4. **Phone first.** Cards stack on phones, assistant on top. No horizontal
   scroll at 320px and 390px; use `minmax(0, 1fr)` for grid columns.

## Must not change (registered with Google and Twilio, or loaded by other sites)

- `web/landing/privacy.html` (including Section 12, `id="sms"`) and
  `web/landing/terms.html`: on the front office's verified Google OAuth
  consent screen and Twilio toll-free verification. Editing the Google
  consent screen triggers a fresh verification.
- `avansa.ai/` must still describe the front office (its card does): it is
  the website on the Twilio toll-free verification for 888 618 8356.
- `widget.js`, `demo.html`, `demo-sites.html`, every `*_demo.html`, the
  icons: business sites and demos load them by URL. Their *addresses* must
  stay; their content can change with care (on 2026-10-27 `widget.js` was
  pointed at `frontoffice.avansa.ai`, and the one `app.avansa.ai/settings`
  link in `privacy.html` became `frontoffice.avansa.ai/settings`; on
  2026-10-28 both became `business.avansa.ai`: a text edit
  at the same URL, which Google and Twilio don't re-review).
- `api.avansa.ai`: untouched (Google OAuth, Twilio and Vapi call it).

**Update 2026-10-27:** the front office landing page and dashboard moved to
`frontoffice.avansa.ai`, and on 2026-10-28 to `business.avansa.ai` (landing page at `/`, from
`web/app/public/landing.html`). `avansa.ai/business` and `app.avansa.ai` (later `frontoffice.avansa.ai`) were
removed with no redirect (no customers yet). The rest of this brief is
history.

## Done when

- [x] `/` is the new company page; `/business` is the old landing page.
- [x] Checked in a browser at 320px, 390px and desktop width: no
  horizontal scroll, cards stack correctly, every link works (`my.avansa.ai`,
  `/business`, `/privacy`, `/privacy#sms`, `/terms`, sign-in, demos).
- [x] `curl -I` on `/privacy`, `/terms`, `/widget.js` and one demo page on the
  Vercel preview returns 200.
- [x] PR includes desktop and phone screenshots of `/` and `/business`, so
  David can review the design before merging; David checks the Vercel
  preview on his phone.

## Status (2026-10-20)

Built on branch `feat/company-home-page`. Checked with Playwright at 320px,
390px and 1440px (no horizontal scroll; cards stack assistant-first under
900px) and on the Vercel preview (all listed paths 200, behind Vercel login,
so checked from a signed-in browser rather than plain `curl -I`). Old
front-office anchors such as `/#pricing` (still linked from
`demo-sites.html`, which must not change) forward to `/business#pricing`.
`www.avansa.ai` now 308-redirects to `avansa.ai`; see
`docs/PRODUCTION_SETUP.md` Step 3d. After review, the two cards were made
equal width (David found it more balanced than a bigger assistant card); the
assistant still comes first. The business card is named "Business Front Office"
(in the nav, card header and footer) rather than "Avansa for Business", so the
name says what it does and matches `/business`. Left for David: check the preview on a
phone, then merge.

## Update (2026-10-21): the assistant's number on its card

The Personal AI Assistant card now shows the number to text, +1 (888)
540-8188, with the same QR code as my.avansa.ai (it encodes
`SMSTO:+18885408188:Hi`), under the sample thread. The SMS opt-in terms sit
right under it, as toll-free verification requires wherever the number
invites a text; they link to my.avansa.ai's privacy and terms, which cover
that number. On phones the QR is hidden (you can't scan the screen you're
holding) and the number is a tap-to-text link. The cards now use CSS subgrid,
so both cards' pictures and bodies line up however tall either picture is.
