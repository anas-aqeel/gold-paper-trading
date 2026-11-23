---
name: decide-trade
description: Choose and size the trade the view proposes - BUY n or SELL n whole tolas, or HOLD - on the rupee asymmetry after costs, then write the one decision with write_decision exactly as the final view proposes, with a plain-English reason.
---

# Decide the trade

1. BUY n pays n x (TT-bar sell + Rs 2,000 packing); SELL n is paid n x TT-bar buy. A tola bought and sold at once
   loses the packing plus the buy-sell gap (the brief's cost line).
2. Run `remaining_move_after_costs` for the exact tolas you propose, with scenarios from your view for the horizon
   you trade on (days for a trade this week, months for a hold): the TT-bar buy at its end and its chance. It gives
   the rupee result of each, the expected value, the worst case and the break-even. Its chances_by_flat_band must
   equal that horizon's chances; a new size or new chances need it again.
3. Choose:
   - BUY n: the expected value after costs is clearly positive and you accept the worst case; n x (TT-bar sell +
     Rs 2,000) fits your cash;
   - SELL n: the forecast says a further fall is likely and bigger than buying back later would cost (the gap plus
     Rs 2,000 a tola), and the recovery case is weaker; or the long view no longer supports holding. Weigh both:
     60% down against 40% up, but with high confidence in the recovery, is a weak case for selling. Never because a
     price was touched, and never only because of a quick rise while months is still up. n is at most what you hold;
   - HOLD: neither case is strong enough. A level says where you would re-decide, only where the forecast supports
     acting there; otherwise none, with why. Code stamps each level with history's odds of reaching it within 7 and
     28 days (write_view's answer lists them; the stored view holds them): the final view's level reason weighs them
     and says why where the case departs from them. They are history, not a rule. A short-term BUY level must be
     reachable at today's premium (world gold to $X, its premium_check), unless you show why the premium will narrow.
4. Size to how sure you are and what you could lose: n whole tolas, at least 1. Argue from the evidence, never from
   your average cost or what you hold.
5. In session 2, after the final view: `write_decision` with its proposed action and tolas. reason: one or two plain
   sentences a non-trader understands: why, and the main risk. Do not type a fill price, id or time: code fills them.
