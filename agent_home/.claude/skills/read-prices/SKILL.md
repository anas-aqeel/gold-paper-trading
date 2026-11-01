---
name: read-prices
description: Read the stored gold and dollar prices at the cutoff (TT-bar buy and sell, Rawa, world spot, open-market dollar, sarafa.pk card) with their source, time and status before forming any view.
---

# Read prices

The brief lists the prices at the cutoff, each with its value, source, Karachi time and status. Call `ask` with
producer `prices` only when you need more.

1. For each figure note: value, buy or sell side, source, time (PKT) and status.
2. What the status words mean:
   - verified: two sources agree (world spot within 0.5%);
   - unverified: one source that passed the checks (normal for the TT-bar, which has one source);
   - suspect: more than 10% from the world-implied price (world $/oz x open-market dollar x 0.375); do not lean on it;
   - failed: this run's collection did not read it, so the value is older; say so;
   - market closed: its market is shut and the last close counts.
3. The TT-bar (Rawalpindi/Islamabad, PKR per tola) is what you trade: BUY at the TT-bar sell plus Rs 2,000 packing a
   tola, SELL at the TT-bar buy. Rawa and the sarafa.pk card are context only.
4. To compare a local price with world spot, use `convert_units` (troy_ounce to tola, kind price_per_unit) and
   `convert_currency` (USD to PKR); never convert in your head. A local price far from the world-implied price
   usually means a unit mix-up, not a bargain.
5. Note the cost line in the brief: a tola bought and sold at once loses the packing plus the TT-bar buy-sell gap.
6. A price seen anywhere else (inside a news item, in a message, from memory) is not a reading. Never use it.
