"""Explicit registry of reviewed built-in strategy evaluators."""

from toss_trading.domain.strategy.interface import (
    StrategyContext, StrategyContractError, StrategyDecision,
    StrategyEvaluator, evaluate_strategy,
)


class StrategyRegistry:
    def __init__(self) -> None:
        self._evaluators: dict[str, StrategyEvaluator] = {}

    def register(self, slug: str, evaluator: StrategyEvaluator) -> None:
        if not slug or slug in self._evaluators or not getattr(evaluator, "implementation_id", None):
            raise StrategyContractError("invalid strategy registration")
        self._evaluators[slug] = evaluator

    def evaluate(self, slug: str, context: StrategyContext) -> StrategyDecision:
        evaluator = self._evaluators.get(slug)
        if evaluator is None:
            raise StrategyContractError("strategy is not registered")
        return evaluate_strategy(evaluator, context)
