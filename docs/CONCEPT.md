# Concept notes

A running record of your ideas for how the agent system should think and work. Each entry has your words, lightly tidied for readability, then a short restatement. **These notes don't design the architecture.** The architecture will be built from these ideas later, when you're ready.

---

## Idea 1: a system that reasons, not a bot (27 Oct 2026)

**Your words**

> I am not asking you to build all the tools because that makes our system deterministic. We would lose one thing: our system could not think out of the box. It would be very deterministic and very predictable, a kind of sophisticated bot. I don't want that system. I want a system that can reason, that can think out of the box, that can make decisions, and that can even create new tools to analyse and give better-quality output. That's why I haven't mapped out the architecture yet: how many agents there are, who the orchestrator is, where things run, who does what, and how.

> (On the two price tools you provided:) Providing you tools was just to give you an example of how you build tools: define the requirement, inspect the source, implement extraction, create a reusable tool, define the output contract, test and document, then integrate and proceed.

**Restatement**
- The goal is an agent that **reasons like Claude Code does**: it decides what to look at, and when its tools aren't enough, **it writes its own analysis tools**, keeps the useful ones and improves them.
- It is **not** a fixed set of pre-built tools wired into a predictable pipeline.
- Your two price tools show the *method* the agent itself should follow when it needs a new capability.
- What stays fixed is only the rules of the paper world: an exact account, records that can't be edited, prices read rather than remembered, and no real money.

---

## Idea 2: a standing team of specialists, an orchestrator that cross-questions, and situation-based trust (28 Oct 2026)

**Your words**

> There are different agents. Everyone does its own part:
> - One agent listens to the predictions of gold prices by famous YouTubers, content creators and signal-givers. It assesses what other traders are saying about gold.
> - One researches geopolitics and broad factors.
> - One researches quick, recent candlestick patterns and graph patterns.
> - One does the long-term strategy: US inflation, the stock market, crypto, geopolitics, wars and things like this.
>
> When all the agents are combined, the main agent starts to think about what decision should be taken, and it should coordinate back with the agent that came up with the prediction. For example, the orchestrator should be able to go back to the agent that said there's a chance of war happening again, and cross-question it: what are the possibilities, how can you say this, what will the effects and after-effects be, how big will the war be, when will it start, what are the chances, what are the geopolitical scenarios, how will the countries involved react.
>
> The orchestrator should not spawn one-time agents. It should be able to coordinate frequently, back and forth, with the agents, not a one-time allocation.
>
> Then the orchestrator thinks: if this is a factor, and the candlesticks are saying this, is it possible that we can purchase the gold right now?
>
> The orchestrator should keep track of this on the basis of each agent. For example, if I gave priority to the candlestick agent's response that we should go up, and we saw a rise, the orchestrator should notice that. It should notice the coordination between the agents, when one agent says up and another says down, and what factors make a prediction correct.
>
> For example, if wars and geopolitics affect the gold rate in the long run, 2 to 3 months, the orchestrator should be able to reason about that: that prediction came true after 3 months. Or maybe the prediction went wrong: what were the factors? Then it can decide to give that agent more priority, to focus more on geopolitics, or to focus more on what others are saying.
>
> Sometimes one agent's prediction will be right, sometimes another's, sometimes both. Sometimes most of the agents will predict one thing and something else will happen. What actually happens tells us **in which scenario which agent should have more voting rights**.
>
> We need to save all this information in a proper way: **not as memory but as a logging mechanism**. On that day I ran this agent and came up with this solution, and these are the reasons and these are the factors. In future I can turn those logs into agent training as well.
>
> The right architecture and the correct flow are still not mapped in my mind. As I come up with interesting concepts, I will share them.

**Restatement**

1. **A standing team of specialist agents**, each with its own area (more can be added later):

| Agent | Area |
| --- | --- |
| Market voices | Predictions from well-known YouTubers, content creators and signal-givers |
| Geopolitics and broad factors | Wars, conflicts, countries' likely reactions |
| Short-term charts | Recent candlesticks and chart patterns |
| Long-term macro | US inflation, the stock market, crypto, wars, over months |

2. **An orchestrator that thinks and decides.** It hears every specialist, weighs them, and decides what to do: buy, wait or sell.
3. **Conversations, not one-off jobs.** The specialists are permanent team members with their own history, not throwaway helpers spawned once. The orchestrator can go back to the same agent again and again and cross-question it about likelihood, timing, scale, the parties involved, reactions, after-effects and the path to gold.
4. **It notices agreement and disagreement.** When agents conflict, it reasons about why. It knows the majority can be wrong.
5. **Trust depends on the situation.** When an outcome is known, the next day or 2–3 months later for slow geopolitical calls, the orchestrator learns which agent was right **in that kind of situation**. Over time this builds **scenario-based voting rights**.
6. **Detailed logs, not memory.** Every run records:
   - the date and which agents ran;
   - what each agent said, with its reasons and factors;
   - the orchestrator's questions and the answers it got;
   - the decision, and later the outcome.

   The logs are designed so they can later be turned into training data for the agents.

**Parts of the current plan this affects** (to revise when we get to them; not changed yet):

| Plan item | Why it clashes |
| --- | --- |
| D14: agents' opinions hidden from the lead until they "earn weight" | Your idea has the orchestrator hear and cross-question every agent, and learn situation-based voting rights |
| D20: fixed daily review routine, where every analyst runs every time | Your idea has the orchestrator drive its own back-and-forth |
| D21: agent limited to fixed tools, no code | Idea 1 needs the agent to be able to create tools |
| The analyst roster in PLAN 2.6 | Replaced by your specialist team: market voices, geopolitics, short-term charts, long-term macro |
| Learning (PLAN 2.7, DESIGN §5): one weight per agent | Becomes weights per agent **per situation** |
| Records (DESIGN §3): predictions and outcomes | Extend to full run logs: every agent's output and reasons, every cross-question and answer |

---

## Idea 3: a decision-model specialist that gives yes/no "stamps" (28 Oct 2026)

**Your words, first version**

> Instead of the LLM taking the final decision, once we have built enough context, we can introduce a decision model, instead of a large language model, to decide whether to buy the gold or not, and in what price range we should buy.

**Your words, clarified**

> The decision model is also another kind of sub-agent, or a specialist agent. When the orchestrator has gathered enough context and done enough cross-questioning and conversation, it calls the decision model with different kinds of scenarios. For example:
> - scenario one, where geopolitics is given a slightly higher vote;
> - another call, where YouTube and content creators are given a slight edge.
>
> So the orchestrator calls the decision model with different scenarios and different inputs: maybe five factors, including geopolitics, trends, candlestick patterns and so on. It asks the decision model whether to hold, sell or buy the gold.
>
> Then the orchestrator asks more questions, back and forth: how much, right now or 2 days later, at what price. **Yes-or-no answers**, the way you'd validate things by asking a real person. **That yes or no is the stamp on your output**, and the decision model provides the stamp.
>
> If the decision model warns not to buy while all the other specialists say otherwise, the orchestrator can go back to the specialists and cross-question them on the basis of the decision model's answer: "I got the opposite output; what do you say?"
>
> It's a flexible flow. **The orchestrator is not a fixed workflow. It's a complete brain** making its own decisions: what to do, what to call, whom to talk to, how to decide.
>
> When all of this is done, the final call goes out: "I am predicting this: we should buy gold at this price, after this time it will go here, this is the stop loss, and this is the target profit." **A complete prediction.**

**Restatement**

1. **The decision model is another specialist** on the team. The orchestrator can call it many times, like the other agents.
2. **Scenario testing.** The orchestrator calls it with different scenarios: the same factors with different weights. For example, geopolitics weighted up in one call, market voices weighted up in another. That shows whether the answer holds up or depends on one view.
3. **Inputs:** a handful of factors, such as geopolitics, trend, candlestick patterns, long-term macro and market voices (about five).
4. **Outputs:**
   - **hold, buy or sell**;
   - **yes/no answers** to the orchestrator's specific questions, such as "buy now?", "or in 2 days?", "at this price?".

   Each yes/no is a **stamp** on the orchestrator's thinking.
5. **Disagreement drives more questioning.** If the stamp contradicts the specialists, for example the model says "don't buy" while they all say "buy", the orchestrator goes back to them and cross-questions them with that contradiction.
6. **The orchestrator is a free-thinking brain, not a fixed workflow.** It chooses what to call, in what order, and how often.
7. **The final call is the orchestrator's complete prediction**, backed by the decision model's stamps. In trading terms:

| Term | Meaning |
| --- | --- |
| **Action** | Buy, hold, sell, or avoid |
| **Entry price** or entry zone | The price, or price range, to buy at |
| **Take-profit** (target) | The price at which to sell for a profit |
| **Stop-loss** | The price at which to sell to limit a loss |
| **Time horizon** (expiry) | By when the target should be reached; after that, a time exit |
| **Position size** | How much to buy |
| **Risk–reward ratio** | (Target − entry) ÷ (entry − stop) |
| **Confidence** | The probability, 0–1, that the call comes true |

These match the fields your requirements already ask for in each prediction record (R§6).

**Still open for later** (no need to answer now):

| # | Question |
| --- | --- |
| 1 | ~~What the decision model is~~ → **answered in Idea 4: Jev by TypeSafe AI** |
| 2 | **The exact factors and their format:** which ~5 factors, and how each specialist's view is turned into an input (direction, strength, confidence, horizon). |
| 3 | **How scenario weights are given:** for example "geopolitics +20%". |
| 4 | **Before there's enough history:** what the decision model learns from at the start, if it's a trained model. |
| 5 | **Logging:** every scenario call, every yes/no stamp, and the final prediction go into the run logs (Idea 2), so the model and the agents can be trained and scored later. |

**Parts of the current requirements and plan this affects** (to revise later; not changed yet):

| Item | Effect |
| --- | --- |
| R§2 | The orchestrator still takes the final decision, but backed by the decision model's stamps |
| D14 | The orchestrator sees and cross-examines every view, rather than having opinions hidden until gated |
| D20 | No fixed routine; the orchestrator drives the flow |
| D7 and D15 | Scoring also covers the decision model's stamps and the scenario calls |

---

## Idea 4: the decision model is Jev, by TypeSafe AI (28 Oct 2026)

**Your words**

> I will provide you the decision model. It's the JEV model, J-E-V. Search this model online; it's a good decision model.

**What Jev is** (researched 28 Oct 2026; all from public third-party write-ups, since TypeSafe publishes no official docs or pricing page):

| Topic | What's known |
| --- | --- |
| **What it does** | A "decision model", not a chatbot. You send a **state** (text or JSON) plus named **questions** with fixed answer options. It returns **probabilities**, never free text. TypeSafe calls it a "System One" model. |
| **Question types** | **Noul**: yes/no, returning a yes-probability from 0 to 1. **Choice**: one of up to 255 options, with a probability for each. **Score**: a level on a rubric you define. Each question sees the same state but not the other questions; they run in parallel. |
| **Training** | "Reinforcement Learning for Calibrated Decisions" (RLCD), aimed at probabilities that mean what they say. Reportedly trained on synthetic data. |
| **Maker and release** | TypeSafe AI, San Francisco; founded 2024; $40M seed round. Early access opened 15 Sep 2026; the version mentioned is 1.13. |
| **Access** | TypeSafe's own API (waitlist; base URL `https://api.typesafe.ai`, endpoint reportedly `/v1/systemone`). Also via OpenRouter (`~typesafe/jev-latest`), Vercel AI Gateway, DigitalOcean and Runware; supported by LiteLLM. **An account and API key are needed** on whichever route is used. |
| **Cost** | About **$0.042 per million input tokens; output free**. One decision with a few thousand tokens of context costs a tiny fraction of a cent. |
| **Speed** | About 70–500 ms per call (TypeSafe); a median of 0.35 s in one independent test |
| **Limits** | 32,000 tokens (state plus longest question). Text and JSON only. Rate limits may change during early access. Data reportedly processed in the US only. |
| **Openness** | **Closed:** no weights, no self-hosting; base model and size undisclosed |
| **Independent checks** | Mixed. One preprint found its calibration better than 16 of 19 LLMs' self-reported confidence. One GitHub test found probabilities off by about 0.11 on average, with "Score" answers overconfident. |
| **Stated weak spots** | **Not a calculator**: arithmetic and date logic are weak. No written explanations. Not for pulling values out of documents. |

**How it fits your concept** (restatement, not design):
- Your **yes/no stamps** are its **Noul** questions, for example "Buy now?" or "Buy within 2 days rather than now?".
- **Hold, buy or sell** is a **Choice** question.
- A rubric, such as "strength of the buy case, 1–5", is a **Score** question.
- **Scenario testing:** the orchestrator sends the same questions with a different **state**, for example the factors with geopolitics weighted up in one call and market voices in another, and compares the probabilities.
- Because it's weak at arithmetic, the orchestrator and tools would **compute the numbers first** (prices, changes, ranges) and put them in the state. Jev judges; it doesn't calculate.
- Every call, with its state, questions and probabilities, goes into the **run logs** (Idea 2). Its stamps can then be scored like any agent's, including how well its probabilities are calibrated.

**Under your requirements (R§1)** — before it's connected, you'll see these (to confirm when you provide it):

| Item | Detail |
| --- | --- |
| Third-party service | Closed model; access route to choose: TypeSafe direct, OpenRouter, Vercel, DigitalOcean… |
| Account and key | One account and one API key, created by you, stored like the other non-financial keys (D27) |
| Cost | About $0.042 per million input tokens |
| Terms | The chosen route's terms of service; no official TypeSafe terms page was found |
| Data | Market context only, sent to a US-processed service; no personal data |

**Sources:**
- [Pooya Golchian: What is Jev](https://pooyagolchian.com/blog/what-is-jev-ai-decision-model-2026/)
- [YourStory](https://yourstory.com/ai-story/what-is-jev-typesafe-ai-decision-model)
- [Level Up: what Jev is and is not](https://levelup.gitconnected.com/understanding-what-jev-is-and-is-not-c0ed013b32f1)
- [C# Corner](https://www.c-sharpcorner.com/article/what-is-jev-in-generative-ai-and-how-does-it-work)
- [Olostep](https://www.olostep.com/blog/jev-ai)
- [Runware listing](https://runware.ai/models/typesafe-jev)
- [OpenRouter](https://openrouter.ai/%7Etypesafe/jev-latest)
- [LiteLLM](https://docs.litellm.ai/blog/typesafe_jev)
- [Zuplo](https://zuplo.com/docs/ai-gateway/jev)
- [LLM Reference](https://www.llmreference.com/provider/typesafe-ai/jev)
- [eesel pricing](https://www.eesel.ai/es/blog/typesafe-jev-precios)
- [MetricNexus](https://metricnexus.ai/blog/jev-benchmarks-pricing)
- [Towards AI](https://pub.towardsai.net/jev-ai-explained-uses-benchmarks-pricing-c5a3b236f779)
- [FreeAPIHub](https://freeapihub.com/blog/jev-ai-model)

---

## Roadmap: build in phases (28 Oct 2026; starts 29 Oct)

**Your words**

> From tomorrow I will start dividing our system into different phases. In each phase we will decide what to build and in how much depth, and we will build the system gradually.
> 1. First, build the necessary tools and make a working system that just makes predictions on the basis of the data it collects.
> 2. The second phase is to optimise these predictions.
> 3. The third phase is adding a reasoning system, so the agent can reason.
> 4. The fourth phase is communication back to the specialist agents.
> 5. The next phase contains logging, decision models, proper reasoning, memory, graph and harness engineering. These are detailed concepts; I will come to that part later.

**Restatement**

| Phase | Goal | Done when (to agree at the start of each phase) |
| --- | --- | --- |
| **1. Tools + a working predictor** | The necessary tools (data collection; your price tools are already in) and a working system that makes predictions from the data it collects | It collects data reliably and writes predictions that can be checked |
| **2. Optimise predictions** | Improve prediction quality | Measured against the data: what improved, by how much |
| **3. Reasoning** | The agent reasons about its predictions (Ideas 1–2) | — |
| **4. Talking back to specialists** | The orchestrator cross-questions the specialist agents, back and forth (Idea 2) | — |
| **5. Logging, decision models, reasoning, memory, graph, harness engineering** | Detailed concepts to come (Ideas 2–4 cover part of this) | — |

**How each phase is run:** at the start of each phase you decide what to build and in how much depth. I propose, you decide, and nothing gets built without your go-ahead.

**Relation to PLAN.md:** PLAN §3 has a different six-phase order (foundation, ledger, agent, learning, dashboard, Season 0). **Your roadmap takes precedence.** The plan's decisions (D1–D28) and the design rules will be pulled in phase by phase as each one needs them.

---

## Idea 5: one output schema; tools grow into specialist agents (29 Oct 2026)

**Your words**

> Build a schema for the tools. For example, a news agent whose job is to research the market: what others are saying, what the news is on geopolitics, and things like that. The response of that tool follows a specific schema, whether the news belongs to geopolitics, predictions from other traders, the local market, wars, global inflation, the US market, US politics and so on.
>
> For phase 1, we build a simple tool that returns its output in that schema only. Later we optimise where to read and the reading strategies, **but the output remains the same.** Output staying the same makes our system consistent and buildable in later runs.
>
> Later we introduce another agent that reads geopolitics news and war conditions, and understands the US economy, global economics, inflation, global stock markets, and predictions from news or other traders. These are different tools or plugins we can add to this category. We might even introduce a specialist agent inside a specialist agent, whose job is to understand geopolitics overall, **but the output of that entire system remains the same**, so the main agent consuming that information doesn't need rebuilding.
>
> Right now it's a single agent with a system prompt and its tools. In phase 1 it has tools to write, read news, read gold prices and read memory. When the system grows, that one agent becomes the orchestrator. It has everything it had before; **the tools just get swapped for specialist agents**: a news agent, or, if we divide news into categories, a geopolitics agent, a breaking-news agent, a crypto-news agent and so on. Each does its own work, comes up with its results and returns them in the same format.
>
> So the output schema must be **flexible**. For example, if later we think out of the box and decide it should also read crypto prices and crypto trends to predict the gold trend, the system should be able to take in that information too.

**Restatement**
- **One output schema** for everything that informs the predictor, whatever its category: geopolitics, wars, the local market, other traders' predictions, US politics, global inflation, the US market, crypto, and categories not yet thought of.
- **The producer can change; the output can't.** A simple phase-1 tool, a specialist agent, or a specialist made of sub-specialists all return the same schema. Improving *where* and *how* to read never changes *what comes out*.
- **Phase 1:** one agent with four tools: write, read news, read gold prices, read memory.
- **Growth by swapping:** the agent becomes the orchestrator, and each tool is replaced by a specialist agent behind the same output. The orchestrator's way of reading results never changes.
- **Open categories:** a new kind of information, such as crypto prices and trends, is added without changing the schema or the consumer.

**Plan items affected**
- Now drafted as a contract: [SCHEMA.md](SCHEMA.md) and [`contracts/`](../contracts/) (Request → Report → Digest, Receipt), with examples and tests.
- [ARCHITECTURE.md](ARCHITECTURE.md) §3: the Opinion became the Report's `view`; Document and Observation stay as stored raw data.
- §2: the tools and specialists (T1, A3) share one output contract.

---

## Idea 6: a surface check first, the deep pipeline only when something happened (29 Oct 2026)

**Your words**

> We don't need to run the aggressive pipeline to understand geopolitics and news again and again. There are two levels of extraction: a surface level and a deep level. The surface level reads the headlines and checks whether there is any breaking news or key decision that could affect the gold price. If nothing like that happened recently, it doesn't run the aggressive pipeline. But if something happened recently that wasn't discussed and analysed in detail in the earlier runs, we run the aggressive, complete pipeline.
>
> So whenever a specialist is called, it first has the memory of what it analysed earlier, and runs the surface check: did anything new happen? If not, it just answers from the memory of the last run: these are the updates. If something really happened that can affect the gold price, it runs the complete pipeline.
>
> The orchestrator also knows whether the specialist ran the surface pipeline or the complete one. If it ran the complete pipeline, the orchestrator needs to analyse deeply and predict in a more sophisticated way. If no breaking news occurred, the orchestrator should pay less attention to, or give less priority to, that specialist, because everything is as usual.
>
> I don't come from a trading background, so this is how I understand it: if nothing breaking happens, the gold price keeps following the basic trend, and technical tools such as candlestick patterns matter more. Correct me if that's not how it works in reality.

**Restatement**
- **Two passes per specialist.** A cheap *surface* pass on every call: read its own last deep analysis, scan what's new since then, and judge whether anything material happened. A *deep* pass, the full pipeline, only when it did.
- **Memory of the last run.** On a quiet day the specialist answers from its last deep analysis plus a short "what changed" note, instead of redoing the work.
- **The orchestrator is told which pass ran**, and spends its own effort accordingly: deep reasoning and cross-questioning after a deep pass, a quick read after a surface pass.
- **Your market belief, to check:** without breaking news, price tends to follow its trend, and chart signals matter more.

**Notes (my corrections and additions, for discussion)**
- **Quiet means "don't re-read", not "ignore".** A specialist's standing view still holds on a quiet day ("conflict risk is still elevated"). The orchestrator should *reuse* it, not drop it. How much each specialist is trusted should still come from its track record in this kind of situation (Idea 2), not from whether it ran deep today. Otherwise slow risks get forgotten.
- **The market belief is partly right.**
  - Big unscheduled news is only one of gold's drivers. Gold also moves on slow forces (US real interest rates, the dollar, central-bank buying, fund flows) and on **scheduled** events: Fed decisions, US inflation and jobs data, and SBP decisions. These aren't "breaking", but they reliably move gold, so the calendar has to count as "something happening".
  - **Expectations matter more than headlines.** News that was widely expected is often already in the price; the move comes from surprises.
  - On genuinely quiet days, "the trend continues, with noise" is a sensible base case, and trend-following has some support in commodities research. Evidence that candlestick patterns predict anything is weak, so the system should *measure* whether chart signals add skill in quiet periods rather than assume it. That's exactly what situation-based trust (Idea 2) does.
  - Locally, quiet world days still leave the rupee, the local premium and the lag (R§4) at work.
- **Guards the gate needs**, so a cheap check doesn't miss what matters:
  - **slow-building stories**: several small changes adding up to a big one, so drift since the last deep run is tracked;
  - **a maximum age**: a deep run at least weekly, whatever happens;
  - **scheduled events**: a deep run before and after each high-impact date on the calendar;
  - **the orchestrator can always ask for a deep run** when it's cross-questioning;
  - **occasional audits on quiet days**: run deep anyway and compare, so we *measure* how often the surface check misses something.

**Plan items affected**
- [SCHEMA.md](SCHEMA.md): the Report says which pass ran, why, the earlier deep report it builds on, how much changed, and whether the view was carried forward or revised. The Digest shows it in one line.
- [ARCHITECTURE.md](ARCHITECTURE.md): the trigger layer's event detection can reuse the surface pass. Specialists' memory is their own last deep Report (§2 L3). Phase 3 onward.
- Requirements R§2 already asks for "re-check quickly or fully"; this gives specialists the same two speeds.

**Decision (30 Oct 2026): accepted**, with Idea 8 ([research 10](research/10-idea8-memory.md), question 3). From phase 3:
- **Code chooses the pass, before the session.** The runtime runs a deep pass when a watch test trips, the last deep pass is 7 days old, 3 minor changes have built up (or one major), a high-impact calendar event falls in the window, or the orchestrator asks. Otherwise it runs a surface pass.
- **The memory of the last run** is the specialist's own carry-forward block, stored inside its write-once Reports and read back with `last_run`.
- **Each Report says which pass ran**, why, how old the last deep pass is, how many new items it saw, and how much changed (`change_size`: none, minor or major).
- **Blind audits.** On about 1 quiet day in 10, code runs a deep pass with no memory of the last run. Comparing its view with the carried one measures how "sticky" the specialist is.

---

## Idea 7 (a question): delayed effects, and moves that already happened (29 Oct 2026)

**Your words**

> A geopolitical move might show its effect only after 3 days. On day one we get the news. Day two and day three are technically quiet days, but the price impact comes on day three or four. How does the orchestrator correctly use the prediction that something happened last week, so the price should go there?
>
> And if the price already rises on day two, then on day three, how does the orchestrator decide whether the price will keep going up, or has already reached the predicted level? Say gold is at Rs 400k per tola, a shocking geopolitical move happens, and on day two the price jumps. On day three, how do we make sure the orchestrator isn't aggressively biased toward rising prices when the rise already happened? There are lots of factors (news, market voices, technical analysis) saying the price must get there, but we don't know if it takes 2 weeks or 3.

**Answer, in short** (details in the chat of 29 Oct)
- **An event stays open after day one.** It becomes a *case* with the price when it happened, the specialist's expected move and time window, and a status (developing, escalating, fading, resolved). Quiet days update the status; they don't close the case.
- **Code measures what has already happened** since the case opened, in world gold and in Karachi, plus how many days of the window are used. The orchestrator then reasons about the **remaining** move, never the original one.
- **Every call starts from today's price, after costs.** The question on day 3 is "from today's price, is a gain bigger than the round-trip cost more likely than not?", not "is this event bullish?".
- **Local delay is mostly mechanical.** Research 08 found the association rate is 100 × the association's quoted $/oz + Rs 22,536, set once per session from a morning world price, with none on Sundays. A world move therefore reaches the Karachi rate within about a session; longer delays come from the world story itself developing.
- **"2 weeks or 3" becomes probabilities.** Past similar events (the R§5 event study, tool B13) say how much of a move is usually done by day 2 and how often it fades. The specialist's expected size and window are scored, so the system learns whether it overestimates.

**Plan items affected**
- Contract: a `case` record for open situations, with each later change stored as a separate `case_event` record, and one code function that measures the move since a case opened (world, Karachi, sessions used). The pass-through gap is shown to you on the dashboard only. The "open cases" table goes in the second stage of the orchestrator's context, after its blind view, not in the Digest as first proposed.
- Brings TOOLS B12 (lag model) and B13 (event study) forward: both specifications, and B13's descriptive event study, move to roadmap phase 2.

**Decision (30 Oct 2026): accepted.** You accepted the final spec ([research 11](research/11-idea7-cases.md)) and asked for it to be applied the same way as Idea 8. The main decisions (all 15 are in research 11):
1. **Cases start in phase 3.** Only the specialist that owns the event's category opens one, on a deep pass, and only it updates it. At most 5 open cases each.
2. **The orchestrator never writes a case.** It sees open cases only after its blind view, in a table of facts, and can ask one tool, `remaining_move_after_costs`, what is left of the expected move after costs. It builds that tool in the workshop to a fixed spec, and you approve it before use.
3. **Price at open** is the price in force at the opening Report's cutoff. Moves are stated and scored on the TT-bar sell.
4. **The window** is 1–24 trading sessions, fixed at open. The deadline counts holidays and never moves. A story that runs on becomes a new case.
5. **Cases are never edited.** Each change is a new `case_event` record. An update either reweights the scenarios or restates them from today's price, and code converts.
6. **Code alone measures the move** (`move_since`, which no model calls), closes a case at its deadline and scores the expected size from phase 3. Range, timing and status are scored from phase 4.
7. **The pass-through gap goes to you on the dashboard only,** until the lag signal passes its test (DESIGN §6.3).
8. **B13's descriptive event study and the B12 and B13 specifications move to roadmap phase 2.** Event-study numbers serve only as the outside view and the scoring baseline.
9. **Case labels like GEO-17** appear in plain-English messages, never in a specialist's Report text.
10. **Your `void` command** waits for the notifier's commands (E2, formerly Telegram commands).

---

## Idea 8: memory in the store, direct reads for the orchestrator, and a memory specialist (30 Oct 2026)

**Your words** (lightly edited; you crossed out the "Store readers" card on the architecture map)

> In our ultimate plan, the store reader tool is directly accessible to the orchestrator. There is a very deep concept of store reader: every specialist maintains its own memory efficiently in the store, so every specialist has access to the store reader, and the orchestrator also has direct access to it, so that it can review its previous predictions precisely.
>
> Or, if there is an ambiguity where the orchestrator needs to read a lot of things on its own to judge the circumstances, the snapshot of the previous prediction, we can put a specialist memory agent here whose only job is to give the predictor enough context about the previous predictions. It can analyse the patterns in the memory, the circumstances of previous predictions, and things like this.

**Answer, in short** (full design, review log and sources: research 10)
- **Yes, the orchestrator reads its own past directly, in every phase.** It can read its past calls, their outcomes, its scores and its lessons. It can also read a **decision snapshot** of exactly what it saw when it made each call, and the store as it stood at that call's cutoff, including items it was never shown. The map was wrong to stop this after phase 2.
- **The "Store readers" card splits in two.** "Source readers" (today's news, macro, calendars, voices) go to the owning specialist from phase 3, so the orchestrator and a specialist never answer the same question. "Memory & fact readers" (prices, lessons, past calls and snapshots, the store at a past cutoff) stay with the orchestrator.
- **Each specialist keeps its memory in the store, as a short carry-forward block inside its own write-once Reports.** The block says what it is watching, with a test for each item, and whether its view changed. Nobody edits it later. This is also the memory Idea 6's surface pass needs.
- **A Memory specialist, `memory_analyst`, from phase 4.** Its job is context about previous predictions: what the circumstances were, similar past calls, and weekly post-mortems. Its limits:
  - Code computes every number, and every claim cites a record.
  - It never makes a forecast and never grades a call.
  - It is on probation: a random A/B test keeps it only if it measurably helps.
- **Two guards.**
  - **Nothing stored after a cycle's cutoff can be read.**
  - **Blind first:** on a follow-up the orchestrator writes a fresh view before it may see its old call. A study found a model changed its answer 32.5% of the time when its earlier answer was hidden, but only 13.1% when shown (Kumaran et al. 2025). That is the bias you worried about in Idea 7.

**Decision (30 Oct 2026): accepted.** Your answer to research 10's four questions: "go with the recommendations and apply it".
1. **Today's sources:** from phase 3 the orchestrator does not read today's raw sources itself. It reads the store at past cutoffs only (`store_as_of`), and today's sources reach it through the specialist that owns them. In phases 1–2 the predictor still reads them itself.
2. **The Memory specialist** starts in phase 4.
3. **Idea 6 is accepted:** code chooses the surface or deep pass before the session, and blind audits measure stickiness (see Idea 6).
4. **Lessons:** you approve each lesson until phase 5. From phase 5 a grader approves and you have a 3-day veto (D16).

Idea 7 was accepted the same day ([research 11](research/11-idea7-cases.md)), so the open-case parts of research 10 are now in.

---

*Next ideas will be added here as you share them.*
