---
name: decide-trade
description: Make the run's one decision with write_decision after the portfolio is shown - BUY n or SELL n whole tolas, or HOLD - from the blind view, the costs and the holdings, with a one- or two-sentence reason.
---

# Decide the trade

After your portfolio is shown, call `write_decision` exactly once.

1. Start from your blind view. Each run is a fresh decision: there are no targets, stops or holding periods, and the
   next run decides again.
2. Costs: BUY n pays n x (TT-bar sell + Rs 2,000 packing); SELL n is paid n x TT-bar buy. A tola bought and sold at
   once loses the packing plus the buy-sell gap (the cost line), so a small expected move does not pay for a round
   trip.
3. Choose one:
   - BUY n: you expect the TT-bar buy to rise by more than the costs; n x (TT-bar sell + Rs 2,000) must not be more
     than your cash;
   - SELL n: you expect the TT-bar to fall, or you want less gold; n is at most the tolas you hold;
   - HOLD: no change; give no tolas.
4. n is a whole number of tolas, at least 1. Size it to how sure you are: a weak view earns a small trade or HOLD.
5. reason: one or two plain sentences: the main driver and the main risk.
6. Do not type a price, id or time: code fills them from the stored prices. Use `convert_units` and
   `convert_currency` for any conversion.
7. Run `self-check` first. If the write is refused, fix exactly what the receipt lists and resend (at most twice).
