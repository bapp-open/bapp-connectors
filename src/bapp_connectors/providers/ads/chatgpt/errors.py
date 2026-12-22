"""Surface malformed responses without including customer data in error details."""

from typing import TypeVar

from pydantic import BaseModel
from pydantic import ValidationError as ModelError

from bapp_connectors.core.errors import ProviderError

Payload = TypeVar("Payload", bound=BaseModel)


def parse(model: type[Payload], payload: object) -> Payload:
    try:
        return model.model_validate(payload)
    except ModelError:
        raise ProviderError("Invalid OpenAI Ads response.") from None
