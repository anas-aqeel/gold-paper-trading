"""Layer 3, AGENTS (ARCHITECTURE A1/A2, T2, X1, X2): the gateway (the model's only tools), the session runner with its
guardrails, the model backends (the real Claude Agent SDK, or a fake model for tests) and the budget governor.

Owner: builder 'agent' (also agent_home/CLAUDE.md and agent_home/.claude/skills/*/SKILL.md). The SDK is imported
lazily inside functions so the package imports without it.
"""
