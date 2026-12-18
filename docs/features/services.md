# Services & pricing

## What it is

The list of services a business offers, each with a duration, a price and an optional
**price note** that says what the price covers. The AI quotes from this list on phone and
web chat. Live for every business.

## Who it's for and why

The owner who charges $129 to come out and look, then quotes the repair on site. If the
list says only "Furnace Repair: $129", the AI tells customers the repair costs $129, and
the owner gets the argument when the bill comes. With the note "diagnostic visit only;
parts and labor quoted on site", the AI gives both together:

> A furnace repair visit is $129. That covers the diagnosis; parts and labor are quoted on
> site.

## How people use it

Settings → **Services & Pricing** → Edit (or Add service):

1. Name, duration and price range.
2. **What it covers (optional)**, under the price: up to 200 characters. Leave it empty
   when the price is the whole cost.
3. Who can do it: the staff skills the service needs.

Saving updates the phone agent too, if it's on. Web chat reads the list on every message.

For a business set up from a file, use `price_note` under `[[services]]`
([OPERATIONS.md](../OPERATIONS.md)). Re-running the file never removes a note the owner
wrote in Settings.

## How it works

| Piece | Where |
|---|---|
| Column | `service_catalog_items.price_note` (`ServiceCatalogItem` in `api/app/models/__init__.py`); empty means no note |
| API | `GET`/`POST`/`PATCH /api/v1/services`; a note is saved on one line, and a blank one is removed (`PriceNote` in `api/app/schemas/__init__.py`) |
| What the AI reads | "Services offered" in `api/app/agents/config/templates/concierge.j2`: the note follows the price in parentheses |
| Screen | `ServicesTab` in `web/app/app/settings/settings-tabs.tsx` |

When at least one service has a note, the AI is also told to say the note every time it
gives that price. With no notes, that rule is left out, so the instructions are exactly
what they were before notes existed.

The note is in the list, not only in the knowledge base, because the AI is told the list
has the final word on prices and it often quotes a price without searching first.

## Known limits

- The owner has to write the note. Nothing warns that a price may be only a visit fee.
- The rule is an instruction to the AI, not something code enforces.

## Tests

- `api/tests/test_service_price_note.py`: the instructions in every booking mode on phone
  and chat, and the Settings API.
- `api/tests/test_onboard_business.py`: the setup file.
- Test Lab: the judge question `price_says_what_it_covers`, asked in the booking, moving and
  after-hours tests.

## History

- 2026-12-17: price notes, after the Test Lab found the AI quoting a $129 visit fee as the
  price of a repair in 3 of 9 chats. With the note: explained in all 12 chats (of 15) where
  the price came up (PR #165).
