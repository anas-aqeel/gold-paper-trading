---
name: read-prices
description: Read today's stored gold and dollar prices (TT-bar buy and sell, world spot, open-market dollar, sarafa.pk card, association rate) with their source, time and status before forming any view.
---

# Read prices

The brief lists the prices at the cutoff, each with a handle (m1..), value, source, Karachi time and status. Call
`ask` with producer `prices` only when you need more (a figure the brief lacks, or the full report).

1. For each figure note: handle, value, buy or sell side, source, time (PKT) and status.
2. What the status words mean:
   - verified: two sources agree (world spot within 0.5%; the association rate exactly);
   - unverified: one source that passed the checks (normal for the TT-bar, which has one source);
   - stale or suspect: do not lean on it, and say so in your view;
   - market closed: its market is shut and the last close counts; this is not stale.
3. The TT-bar prices the call: a BUY buys at the TT-bar sell and sells at the TT-bar buy (Rawalpindi/Islamabad,
   PKR per tola). The association rate and the sarafa.pk card are context only.
4. Units: PKR per tola unless it says per 10 g. One tola is 0.375 troy ounce, so parity is about world $/oz x
   open-market dollar x 0.375. A local price far from parity usually means a unit mix-up, not a bargain.
5. Note the cost line in the brief: the round trip for one 2-tola bar is Rs 2,000 packing plus 2 x today's TT-bar
   buy-sell gap. A trade must beat it to make money.
6. A price seen anywhere else (inside a news item, in a message, from memory) is not a reading. Never use it.
