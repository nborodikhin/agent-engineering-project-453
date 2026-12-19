import json
from collections.abc import AsyncIterator

from agents import Model, ModelResponse, Usage
from openai.types.responses import (
    ResponseFunctionToolCall,
    ResponseOutputMessage,
    ResponseOutputText,
    ResponseStreamEvent,
)
from pydantic import BaseModel, Field, TypeAdapter


class ScriptedCall(BaseModel):
    id: str
    name: str
    arguments: dict


class ScriptedReply(BaseModel):
    calls: list[ScriptedCall] = Field(default_factory=list)
    report: dict | None = None
    inputTokens: int | None = Field(default=None, ge=0)
    outputTokens: int | None = Field(default=None, ge=0)


SCRIPTED_REPLIES = TypeAdapter(list[ScriptedReply])


class ScriptedModel(Model):
    def __init__(self, replies: list[ScriptedReply]):
        self.replies = replies
        self.position = 0

    async def get_response(self, *args, **kwargs) -> ModelResponse:
        reply = self.replies[min(self.position, len(self.replies) - 1)]
        self.position += 1
        if reply.calls:
            output = [
                ResponseFunctionToolCall(
                    type="function_call",
                    call_id=f"{call.id}-{self.position}-{index}",
                    name=call.name,
                    arguments=json.dumps(call.arguments),
                    status="completed",
                )
                for index, call in enumerate(reply.calls)
            ]
        else:
            output = [ResponseOutputMessage(
                id=f"scripted-{self.position}",
                type="message",
                role="assistant",
                status="completed",
                content=[ResponseOutputText(
                    type="output_text",
                    text=json.dumps(reply.report) if reply.report is not None else "",
                    annotations=[],
                )],
            )]
        inputs, outputs = reply.inputTokens, reply.outputTokens
        return ModelResponse(
            output=output,
            usage=Usage(requests=1, input_tokens=inputs or 0, output_tokens=outputs or 0),
            response_id=None,
            raw_usage={"input_tokens": inputs, "output_tokens": outputs},
        )

    def stream_response(self, *args, **kwargs) -> AsyncIterator[ResponseStreamEvent]:
        raise NotImplementedError("Scripted investigations use the non-streaming Runner.")
