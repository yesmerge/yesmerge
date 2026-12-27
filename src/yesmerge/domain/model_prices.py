"""The list price of each model, by the model id that transcripts and rollouts record. The one place
the prices live, beside the model roles of `yesmerge.domain.model_roles`. A price change is a
release of YesMerge."""

from yesmerge.models.usage import TokenPrices

#: Read on 2026-09-28. The Claude rows come from https://platform.claude.com/docs/en/about-claude/pricing,
#: with the 1-hour cache write price, because every cache write in this machine's transcripts on
#: 2026-09-28 was a 1-hour write. The GPT rows come from the Standard tier of
#: https://developers.openai.com/api/docs/pricing, with the short-context price. The gpt-5.6-sol
#: row is the promotional price, which the page holds through at least 2026-11-21. The
#: claude-sonnet-5-5 row was read again from the same Claude page on 2026-11-01. The gpt-6.1-sol row was
#: read from the same GPT page on 2026-10-07. The agent read the gpt-6.1-terra row from the same GPT
#: page on 2026-11-01, with the 30-minute cache write price, as every GPT row has. The gpt-5.6-sol and
#: gpt-5.6-terra rows stay, because closed work items and recorded review runs name those ids. The
#: claude-haiku-5-5 row was read from the same Claude page on 2026-11-01, with the price for prompts up
#: to 100,000 tokens, because the usage fallback call sends one token. The claude-haiku-4-5-20251001
#: row stays, because recorded runs name that id. The agent read the claude-fable-5-2 and
#: claude-sonnet-4-6 rows from the same Claude page on 2026-11-14, because recorded messages name
#: those ids. The agent read the gemini-4-argon-high row on 2026-11-14 from the Standard tier of
#: https://aistudio.google.com/docs/pricing, the row of `gemini-4-argon`. The row holds the price from
#: 2026-12-01, because the page halves the price only until 2026-11-30, and the benchmark of the
#: vendors runs later. The page names no cache write price, because the model caches only on its own,
#: so the row puts the input price there. The agent read the gemini-4-hydrogen-high row on 2026-11-16 from
#: the same tier of the same page, the row of `gemini-4-hydrogen`, which names no date of a price change.
#: The row puts the input price at the cache write price too, for the same reason. The agent read the
#: gemini-4-neon-high row on 2026-11-22 from the same tier of the same page, the row of `gemini-4-neon`.
#: That row names no date of a price change, and holds the same caching note. So the row puts the input
#: price at the cache write price too. The gemini-4-argon-high row stays, because recorded runs name that id.
#: The agent read the gpt-6.2-sol row from the same GPT page on 2026-11-22. The gpt-6.1-sol row stays,
#: because recorded runs name that id. The agent read the gemini-helium-high row on 2026-12-20 from the
#: Standard tier of https://aistudio.google.com/docs/pricing, the row of `gemini-helium`. The row puts the input
#: price at the cache write price too, because the page names no other cache write price before 2027-01-12.
#: The gemini-4-hydrogen-high row stays, because recorded runs name that id. The agent read the
#: claude-opus-5-6 row from the same Claude page on 2026-12-27. The claude-opus-5-5 row stays, because
#: recorded runs name that id.
MODEL_PRICES: dict[str, TokenPrices] = {
    "claude-fable-5-1": TokenPrices(input=10, output=50, cache_write=20, cache_read=0.25),
    "claude-fable-5-2": TokenPrices(input=8, output=40, cache_write=16, cache_read=0.2),
    "claude-haiku-4-5-20251001": TokenPrices(input=1, output=5, cache_write=2, cache_read=0.1),
    "claude-haiku-5-5": TokenPrices(input=0.1, output=0.5, cache_write=0.2, cache_read=0.01),
    "claude-opus-5-5": TokenPrices(input=4, output=20, cache_write=8, cache_read=0.2),
    "claude-opus-5-6": TokenPrices(input=4, output=20, cache_write=8, cache_read=0.2),
    "claude-sonnet-4-6": TokenPrices(input=3, output=15, cache_write=6, cache_read=0.3),
    "claude-sonnet-5": TokenPrices(input=2, output=10, cache_write=4, cache_read=0.2),
    "claude-sonnet-5-5": TokenPrices(input=2, output=10, cache_write=4, cache_read=0.1),
    "gemini-4-argon-high": TokenPrices(input=4, output=20, cache_write=4, cache_read=0.2),
    "gemini-4-hydrogen-high": TokenPrices(input=1.5, output=7.5, cache_write=1.5, cache_read=0.075),
    "gemini-4-neon-high": TokenPrices(input=3, output=15, cache_write=3, cache_read=0.15),
    "gemini-helium-high": TokenPrices(input=1.5, output=7.5, cache_write=1.5, cache_read=0.075),
    "gpt-5.6-sol": TokenPrices(input=4, output=20, cache_write=5, cache_read=0.4),
    "gpt-5.6-terra": TokenPrices(input=2, output=12, cache_write=2.5, cache_read=0.2),
    "gpt-6.1-sol": TokenPrices(input=2, output=10, cache_write=2.5, cache_read=0.1),
    "gpt-6.1-terra": TokenPrices(input=1, output=5, cache_write=1.25, cache_read=0.05),
    "gpt-6.2-sol": TokenPrices(input=2, output=10, cache_write=2.5, cache_read=0.1),
}
