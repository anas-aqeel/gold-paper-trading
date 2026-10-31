---
name: write-call
description: Write exactly one call with write_prediction - BUY or AVOID one 2-tola bar at market, target and stop on the TT-bar buy, the fixed 12-trading-day horizon, confidence, expected net return, P(E) and a two-sentence reason.
---

# Write the call

After your final view, call `write_prediction` exactly once.

1. BUY or AVOID one 2-tola 24K bar at market. BUY when your final view expects the round trip to pay after costs;
   otherwise AVOID. Every run makes one call; there is no "no call".
2. Levels are on the TT-bar buy (the price you would sell at), PKR per tola, digits only, as strings:
   - target: above today's TT-bar sell; for a BUY, more than today's TT-bar sell + Rs 1,000 a tola (the Rs 2,000
     packing over 2 tola);
   - stop: below today's TT-bar buy (the side it is judged on: a stop at or above today's TT-bar buy would sell at
     the next reading with no price move at all);
   - for an AVOID, give the levels of the buy you are declining, the same way: the outcome is measured on them.
3. The horizon is fixed by code at 12 trading days and the size at one 2-tola bar. Do not type the entry price, ids
   or times: code fills them in from the stored prices.
4. confidence: the chance the call comes true (BUY: target before stop and deadline, after costs; AVOID: buying now
   would net zero or less after 12 trading days). It must agree with your final view and P(E).
5. expected_net_return_pct: your expected return after costs, in percent, for example "0.40" or "-0.80".
6. p_event: the same P(E) as in your final view.
7. rationale: one or two plain sentences: the main driver and the main risk.
8. Run `self-check` first. If the write is refused, fix exactly what the receipt lists and resend (at most twice).
