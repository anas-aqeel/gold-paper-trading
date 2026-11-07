# Development rules for coding agents (not shipped)

docs/DEV.md is the rulebook and wins over any skill, including ponytail.

Writing (the owner's standing rule): code, docs, READMEs, commit messages and replies are short, precise and only what is relevant. No history, review logs, status narrative or repeated explanations in READMEs. Replies to the owner are executive: decisions, results, what is needed from them.

Review gate (the owner's standing rule): every file must be needed now, not nice to have. If the same logic fits in 3 lines, it is 3 lines, not 10–15. Prefer deleting to adding. A review fails if it finds an unneeded file or stretched code.

Site access (the owner's decision, 1 Nov 2026): robots.txt is not checked during private paper testing; permission is sought before going public. Kitco's terms, which bar robots, are set aside during private testing only (owner, 7 Nov 2026); its formal permission is sought before going public. Other sites whose terms bar robots stay out. A 401/403 still pauses the source; never evade a block (no spoofed user agents, proxies or retries around it). Exception (owner, 7 Nov 2026): the Scrapling test on the VPS uses all of Scrapling's features (stealth browser, fingerprints, retries) on sites that do not block us; a site that blocks us is never forced open; its use in the live system is decided after the test.

Ponytail runs only when typed: `/ponytail` (full or lite, never ultra) while building, `/ponytail-review` on every change before commit, `/ponytail-audit` before each release tag.

- "Installed dependency" means only claude-agent-sdk, jsonschema, pytest (DEV.md §4 rule 13). Never import the SDK's own dependencies.
- Tests follow DEV.md: pytest, checked against tests/contract/reference.py where it defines the rule. "One small test" is not our bar.
- Not findings, never delete or merge: the reference.py twins (rule 10; when the owner removes a rule, both copies go), single-implementation interfaces (Notifier, Transport, Clock, StoreWriter). contracts/ holds Phase 1 records only; once Phase 1 is live, record fields are only added, never renamed.
- Conversions are required: UTC strings (rule 7), Decimal money, never float (rule 8).
- A fix in a file you do not own goes through DEV.md §6.
- No `shortcut:` comments.
- When a task asks for a fixed output format (for example raw JSON), that format wins over any skill's reply format.
- Nothing ponytail goes under agent_home/.
