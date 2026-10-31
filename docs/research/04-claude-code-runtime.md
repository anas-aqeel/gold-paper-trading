# Research 04: Claude Code on a Max plan, headless, 24/7 on a VPS

> **Notes added after review** (PLAN v0.3):
> - The Consumer Terms also bar automated access "except… where we otherwise explicitly permit it". Documented script use with `setup-token` arguably counts as permitted, but heavy unattended use is a grey zone.
> - WebFetch can be limited to domains; **WebSearch can't**. v0.3 gives Claude no open web (D21).
> - A machine-wide managed-settings file would also lock down your own interactive Claude Code. v0.3 gives the agent a private policy view instead (DESIGN §7.2).

Researched Oct 26, 2026. [V] means read in an official Anthropic doc or support article; the key quotes were re-checked against saved copies. [U] means unverified or from a secondary source. Not legal advice.

## Bottom line

- Running Claude Code headless from cron or systemd timers with your Max subscription is documented and currently allowed for personal use.
- The constraint: "Advertised usage limits for Pro and Max plans assume ordinary, individual usage of Claude Code and the Agent SDK." [V] (https://code.claude.com/docs/en/legal-and-compliance)
- Design for it: deterministic code does the 24/7 work, and Claude is called only at judgement points.
- Two version risks:
  - `--bare` mode doesn't read the subscription token, and the docs say `--bare` "will become the default for `-p` in a future release". [V] (https://code.claude.com/docs/en/headless)
  - So **pin the Claude Code version** and re-test auth before every upgrade.

## 1. Headless use and authentication

**Basic behaviour**
- `claude -p` exits 0 on success and non-zero on failure, printing the failure as the result. [V]
- Output formats: `--output-format text|json|stream-json`, plus `--json-schema`. JSON output includes `session_id`, `total_cost_usd` and `structured_output`. [V] (https://code.claude.com/docs/en/cli-reference)

**Flags that matter** [V]
- `--resume` and `--continue`.
- `--max-turns`, which errors when the limit is reached.
- `--max-budget-usd`, checked against a client-side cost estimate. [U] Whether it's meaningful on a subscription is unclear.
- `--allowedTools`, `--disallowedTools` and `--tools`.
- `--permission-mode` and `--permission-prompts none`, which denies prompts nobody can answer.
- `--append-system-prompt[-file]`.
- `--mcp-config` and `--strict-mcp-config`.
- `--settings`, `--setting-sources` and `--no-session-persistence`.
- `--effort`, `--model` and `--fallback-model`.

**Permissions** [V] (https://code.claude.com/docs/en/permission-modes, https://code.claude.com/docs/en/permissions)
- From v2.1.302, `-p` runs start in Manual mode, and calls that need approval are denied unless an allow rule or hook approves them.
- `dontAsk` mode auto-denies anything not pre-approved.
- Rules are checked deny, then ask, then allow. An allow rule can't override a deny.
- In a folder that was never trusted, `-p` ignores the project's `permissions.allow` but still runs its hooks. Put allow rules in user or managed settings, or pass them as flags.
- The docs warn that Bash deny rules are **not a security boundary**. Use the sandbox, or better, don't give Claude a shell.

**Sandboxing** [V] (https://code.claude.com/docs/en/sandboxing)
- On Linux it uses bubblewrap. Settings include a network domain allowlist, filesystem read denies, `allowUnsandboxedCommands: false` and `failIfUnavailable: true`.
- Hooks and local MCP servers run **outside** the sandbox, with full access, so treat them as trusted code.

**Authentication** [V] (https://code.claude.com/docs/en/authentication)
- `claude setup-token` generates a **one-year OAuth token**, used as the `CLAUDE_CODE_OAUTH_TOKEN` environment variable. It's "for CI pipelines, scripts". It needs a Pro, Max, Team or Enterprise plan and can only make model requests.
- If `ANTHROPIC_API_KEY` is set, it takes precedence. It must stay unset to honour your no-API-key decision.

## 2. Is scheduled use permitted, and what are the limits?

**What the terms say**
- Consumer Terms §3 bans automated access "Except when you are accessing our Services via an Anthropic API Key or where we otherwise explicitly permit it". [V]
- Explicit permission is documented for `setup-token` in scripts, and in a support article: "You can still use the Claude Agent SDK, `claude -p`, and third-party apps with your subscription limits." [V] (support.claude.com article 15036540)
- The Max article: "we may limit your usage in other ways… at our discretion." [V]
- [U] In August 2025, Anthropic introduced weekly limits citing users "running Claude Code continuously in the background, 24/7" (press quotes). Lesson: an always-on Claude loop is exactly the pattern to avoid.

**Limits**
- [V] Max 5x and Max 20x get 5× and 20× Pro's per-session allowance.
- [V] The session window resets every 5 hours, plus weekly limits. No absolute numbers are published. (support article 11049741)

**When a limit is hit**
- [V] Claude Code "blocks further requests until the reset time" (https://code.claude.com/docs/en/errors).
- [V] A `StopFailure` hook receives `error: rate_limit`. Rate-limit events report `utilization`, `resets_at` and a `five_hour` or `seven_day` type.
- [U] The exact `-p` exit output when limited isn't documented. Handle any non-zero exit as "try later".

**Extra usage**
- [V] Opt-in, billed at API rates, with a monthly cap. **Leave it off** for a hard ceiling with no bills.

## 3. Agent SDK with a subscription

- [V] The docs say: "Unless previously approved, Anthropic does not allow third party developers to offer claude.ai login or rate limits for their products, including agents built on the Claude Agent SDK."
- [V] Elsewhere the docs say `CLAUDE_CODE_OAUTH_TOKEN` works for SDK and automated environments, and SDK use draws from subscription limits.
- So the docs are mixed. **Plain `claude -p` is the clearer path** for your no-API-key setup.

## 4. Claude Code features for an autonomous agent

- [V] `-p` without `--bare` loads `CLAUDE.md`, skills, subagents (`.claude/agents`), hooks and MCP servers.
- [V] Subagents support `tools`, `disallowedTools`, `model`, `maxTurns` and `mcpServers`.
- [V] Hooks:
  - A `PreToolUse` hook exiting with code 2 blocks a call even when an allow rule matches.
  - Hooks can fail closed (`"onFailure": "block"`).
  - Security hooks belong in settings files, not in agent frontmatter, which is skipped in untrusted folders.
- [V] MCP:
  - If an MCP server fails to start, a `-p` run **continues without its tools**.
  - The orchestrator must check `mcp_servers` and `mcp_server_errors` in the init event and abort if the ledger tools are missing.
- [V] Scheduling:
  - `/loop` tasks expire after 7 days.
  - Cloud scheduled tasks run on Anthropic's cloud without your VPS files.
  - Desktop tasks need the desktop app.
  - **On your VPS, use systemd timers or cron.**

## 5. The financial-use clause

- [V] Consumer Terms §3: you may not "rely upon the Services, the Materials, or the Actions to buy or sell securities or to provide or receive advice about securities, commodities, derivatives, or other financial products or services, as Anthropic is not a broker-dealer or a registered investment adviser…" (https://www.anthropic.com/legal/consumer-terms). Your requirements paraphrase it correctly; it's in the Consumer Terms, not the Usage Policy.
- [V] The Usage Policy (version effective Nov 12, 2026) marks personalised buy/sell/hold recommendations as high-risk, and excludes "Internal drafting, research, summarization, or analysis that is not the ultimate High-risk AI Recommendation delivered."
- Paper trading as a research test fits. Every real purchase stays your own decision, as R§1 already says.

## Design implications

**Usage**
- A systemd timer starts a deterministic Python orchestrator. It does data collection, checks, risk rules and ledger maths.
- `claude -p` is called only at judgement points, with a small pre-digested input, structured JSON output, a capped number of turns and no session persistence.
- A circuit breaker keeps a daily session budget, backs off when rate-limit utilisation is high, and waits for `resets_at` when rejected.
- Extra usage stays off.

**Safety**
- No broker or order-capable credentials exist on the box. This is the one control that truly guarantees no real orders.
- Claude runs as a dedicated unprivileged Linux user.
- An OS-level outbound allowlist is optional but recommended.
- Root-owned managed settings that user and project settings can't override:
  - deny shell and web tools except what's needed;
  - read-deny secrets;
  - disable bypass mode;
  - a fail-closed `PreToolUse` hook;
  - `dontAsk` mode allowing only the project's own MCP tools and read tools.
- The token lives in a mode-0600 systemd `EnvironmentFile`.
- The project's own MCP tool server runs outside the sandbox, so it's written as trusted, paper-only code with strict input validation and no network access.
