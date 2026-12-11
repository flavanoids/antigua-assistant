# Skill: LocalSend Direct Delivery

**Status:** Active
**Pipeline stage:** LAN delivery, peer to peer. No push servers or accounts.

---

## What It Does

Sends route cards (with a map), recipes, ingredient checklists and
shopping/to-do lists to a phone over the home Wi-Fi with the open-source
[LocalSend](https://localsend.org/) app.

| Say | Sends |
|---|---|
| "Send directions to my phone" / "send this to my phone" | the last trip asked about (within an hour) |
| "Send directions to Lowe's to my phone" | that place |
| "How long to get to Micro Center?" | the reply also sends the route when the phone answers (`auto_send`) |
| "Send this recipe to my phone" | the open recipe: ingredients (scaled, swaps noted) + steps |
| "Send the ingredients list to my phone" | the ingredients only, as a checklist |
| "Send my grocery list / to-do list to my phone" | that list as a checklist |

"Send this to my phone" means the recipe while cooking is more recent than
the last trip, else the trip. Every card is one self-contained HTML page
(inline CSS, no scripts or remote assets). Checkboxes tick in the browser
but aren't saved.

## Setup

1. Install LocalSend on the phone. Optional: Settings → **Quick Save** on,
   so no Accept tap is needed. Without it Antigua waits up to
   `accept_timeout_seconds` for the tap, in the background.
2. Note the phone's **device name** in LocalSend.
3. In `server/config/server.yaml` on the primary and the backup:
   ```yaml
   localsend:
     enabled: true
     target_alias: "My Phone"   # the LocalSend device name (found by multicast), or
     target_ip: ""              # a fixed IP instead
     auto_send: true
   ```

**iOS:** the LocalSend app only receives while it's open in the foreground.
Antigua checks the phone answers before saying anything. If it doesn't,
it says "I can't reach your phone. Open LocalSend on it and ask me again."
An auto-send just stays quiet.

## How It Works

- Target: `target_ip`, or `target_alias` resolved by a multicast announce
  on 224.0.0.167:53317 from the LAN interface (`interface`, default the
  default route's). The IP is cached 10 minutes and re-checked by name.
- HTTPS first (LocalSend's self-signed certificate is accepted), then HTTP
  when TLS fails (encryption off in the app). A dead address fails fast,
  without a second try.
- `deliver()` probes `/api/localsend/v2/info` (1.5 s), then builds and
  sends the files in a background thread. The reply never waits for the
  map render or the Accept tap.
- Auto-send runs the probe alongside the route lookup. It only covers
  stores and businesses (not home or favorites) on "how long", "closest"
  and "before they close" questions, once per place per 30 minutes.

## Files

- `server/antigua_core/localsend.py`: client, discovery, `deliver()`
- `server/antigua_core/phone_cards.py`: recipe and list pages
- `server/antigua_core/commute.py`: route card (`render_route_card`, `directions_files`)
- `server/antigua_core/routemap.py`: route map PNG
- `server/antigua_core/pipeline.py`: `_handle_send_to_phone` (recipes, lists)
- `tests/test_localsend.py`, `tests/test_commute.py`, `tests/test_pipeline.py`
