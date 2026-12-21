"""Dynamic model routing: cheap model for simple questions, strong model for complex ones.

A rule-based score (no extra LLM call) decides. Optionally, in the uncertain band, the fast
model breaks the tie. The engine also escalates to the strong model when a repair is needed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_RULES = [(re.compile(p, re.I), w, label) for p, w, label in [
    (r"\b(compare|versus|vs\.?|difference between|better than)\b", .30, "comparison"),
    (r"\b(trend|over time|month[- ]over[- ]month|year[- ]over[- ]year|growth|change in|rate of change|"
     r"moving average|running total|cumulative)\b", .35, "time-series"),
    (r"\b(correlat\w*|median|percentile|quantile|std|variance|distribution)\b", .35, "statistics"),
    (r"\b(why|explain|reason|root cause|insight|recommend\w*)\b", .30, "reasoning"),
    (r"\b(cohort|retention|churn|funnel|rank\w*|partition|per \w+ per \w+)\b", .30, "analytics"),
    (r"\b(never|not in|without any|haven'?t|hasn'?t|no orders|no purchases)\b", .25, "negation"),
    (r"\b(more than the average|above average|below average|than average)\b", .25, "subquery"),
    (r"\b(forecast|predict\w*|projection)\b", .40, "forecast"),
]]
_SIMPLE = re.compile(r"^\s*(how many|count|number of|what is the (total|average|max|min|sum)|list|show|which)\b", re.I)


@dataclass(frozen=True)
class Route:
    tier: str            # "fast" | "strong"
    score: float
    reasons: tuple = ()


class Router:
    def __init__(self, threshold: float = 0.45, enabled: bool = True):
        self.threshold, self.enabled = threshold, enabled

    def score(self, question: str, n_tables: int = 1) -> tuple[float, list[str]]:
        words = len(question.split())
        reasons = [label for rx, _, label in _RULES if rx.search(question)]
        s = sum(w for rx, w, _ in _RULES if rx.search(question))
        s += .15 if words > 30 else .08 if words > 18 else 0
        s += .10 if len(re.findall(r"\b(and|then)\b", question, re.I)) >= 2 else 0
        s += .15 if n_tables >= 4 else .08 if n_tables >= 3 else 0
        if _SIMPLE.match(question) and words <= 14:
            s -= .15
            reasons.append("simple-pattern")
        return max(0.0, min(1.0, s)), reasons

    def route(self, question: str, n_tables: int = 1, classifier=None) -> Route:
        """classifier(question) -> True if complex; only called in the uncertain band."""
        if not self.enabled:
            return Route("strong", 0.0, ("routing-off",))
        s, reasons = self.score(question, n_tables)
        if classifier and self.threshold - .15 <= s < self.threshold + .15:
            complex_ = classifier(question)
            return Route("strong" if complex_ else "fast", s, tuple(reasons) + ("llm-tiebreak",))
        return Route("strong" if s >= self.threshold else "fast", s, tuple(reasons))
