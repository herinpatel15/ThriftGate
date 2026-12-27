"""Check 2: does the quote really exist in the source text?

This catches invented quotes. It cannot tell whether a real quote answers the question.
"""

import re

from thriftgate.checks.types import QuoteTask, Verdict

_STRAIGHT_QUOTES = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"'})


def _normalise(text: str) -> str:
    """Ignore differences in layout and quote style. Keep words, case and punctuation."""
    return " ".join(text.translate(_STRAIGHT_QUOTES).split())


def check_quote(answer: str, task: QuoteTask) -> Verdict:
    quote = _normalise(answer)
    if len(quote) >= 2 and quote[0] == quote[-1] and quote[0] in "\"'":
        quote = quote[1:-1].strip()

    if len(re.findall(r"\w+", quote)) < task.min_words:
        return Verdict(False, f"quote is shorter than {task.min_words} words")

    # The two guards stop "art is long" from matching inside "smart is longer".
    if re.search(rf"(?<!\w){re.escape(quote)}(?!\w)", _normalise(task.source)):
        return Verdict(True, "quote found in the source")
    return Verdict(False, "quote not found in the source")
