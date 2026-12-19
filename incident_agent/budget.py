from time import monotonic

from agents import RunHooks
from pydantic import BaseModel, ConfigDict, Field


class InvestigationConfig(BaseModel):
    model_config = ConfigDict(strict=True)

    maxTurns: int = Field(default=25, ge=0)
    maxToolCalls: int = Field(default=50, ge=0)
    maxModelCalls: int = Field(default=40, ge=0)
    timeoutMs: int = Field(default=600_000, ge=0)
    outputBytes: int = Field(default=26_000, ge=0)
    system: str | None = None


class BudgetExceeded(Exception):
    pass


class InvestigationBudget(RunHooks):
    def __init__(self, config: InvestigationConfig):
        self.config = config
        self.deadline = monotonic() + config.timeoutMs / 1000
        self.tool_calls = 0
        self.tool_limit_reached = False
        self.model_calls = 0
        self.model_responses = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.cost = 0

    def time_left(self) -> float:
        seconds = self.deadline - monotonic()
        if seconds <= 0:
            raise BudgetExceeded("TIME_BUDGET")
        return seconds

    def start_tool(self) -> bool:
        self.time_left()
        if self.tool_calls >= self.config.maxToolCalls:
            self.tool_limit_reached = True
            return False
        self.tool_calls += 1
        return True

    async def on_llm_start(self, context, agent, system_prompt, input_items):
        self.time_left()
        if self.tool_limit_reached:
            raise BudgetExceeded("TOOL_BUDGET")
        if self.model_calls >= self.config.maxModelCalls:
            raise BudgetExceeded("MODEL_BUDGET")
        self.model_calls += 1

    async def on_llm_end(self, context, agent, response):
        self.model_responses += 1
        usage = response.raw_usage or {}
        inputs = usage.get("input_tokens", usage.get("prompt_tokens"))
        outputs = usage.get("output_tokens", usage.get("completion_tokens"))
        cost = usage.get("costUsd", usage.get("cost_usd"))
        self.input_tokens = _add_known(self.input_tokens, inputs)
        self.output_tokens = _add_known(self.output_tokens, outputs)
        self.cost = _add_known(self.cost, cost)

    def summary(self) -> dict:
        known = self.model_calls > 0 and self.model_calls == self.model_responses
        return {
            "calls": self.tool_calls,
            "turns": self.model_calls,
            "inputTokens": self.input_tokens if known else None,
            "outputTokens": self.output_tokens if known else None,
            "costUsd": self.cost if known else None,
        }


def _add_known(total, value):
    return total + value if total is not None and type(value) in (int, float) else None
