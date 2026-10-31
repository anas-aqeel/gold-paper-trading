"""Layer 6, INTERFACES: the notifier (email through Gmail replaced Telegram, 31 Oct 2026) and the message composer.

Owner: builder 'ops'. Producers queue in a file outbox; the sender service delivers by email through Gmail
(adapter 'gmail_smtp') once its app password is entered. WhatsApp may come later; the interface does not change.
"""
