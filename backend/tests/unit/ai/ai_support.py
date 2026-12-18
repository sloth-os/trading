"""Helpers of the AI unit tests: a scripted client factory and service wiring on a temporary database."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select

from app.ai.providers import ProviderCreate, ProviderService
from app.ai.service import LLMService
from app.ai.usage import UsageMeter
from app.core.config import Settings
from app.core.security import SecretBox, make_secret_box
from app.db.models import LLMUsage
from app.db.session import Database
from app.llm.demo import ScriptedClient, ScriptStep
from app.llm.guard import EgressPolicy
from app.llm.types import EndpointConfig, LLMRequest
from app.llm.urls import normalize_base_url

API_KEY = "sk-test-0123456789abcdefSECRET"
BASE_URL = "https://llm.example.com/v1"

Step = ScriptStep | str | Callable[[LLMRequest], ScriptStep | str]


class FakeFactory:
    """Stands in for ``LLMFactory``: every client is a :class:`ScriptedClient` fed from one script."""

    def __init__(self, settings: Settings, steps: Iterable[Step] = ()) -> None:
        self.policy = EgressPolicy.from_settings(settings)
        self.steps: list[Step] = list(steps)
        self.endpoints: list[EndpointConfig] = []
        self.clients: list[ScriptedClient] = []

    def script(self, *steps: Step) -> None:
        self.steps.extend(steps)

    def normalize_base_url(self, protocol: str, url: str) -> str:
        return normalize_base_url(protocol, url, allow_http=self.policy.http_allowed)

    def client_for(self, endpoint: EndpointConfig, **_options: Any) -> ScriptedClient:
        self.endpoints.append(endpoint)
        steps, self.steps = self.steps, []
        client = ScriptedClient(steps, endpoint=endpoint)
        self.clients.append(client)
        return client

    @property
    def requests(self) -> list[LLMRequest]:
        return [request for client in self.clients for request in client.requests]


@dataclass
class AIStack:
    settings: Settings
    db: Database
    box: SecretBox
    factory: FakeFactory
    meter: UsageMeter
    providers: ProviderService
    llm: LLMService

    async def add_provider(self, owner_id: int | None, name: str = "Mine", **fields: Any) -> int:
        data = ProviderCreate(
            name=name,
            protocol=fields.pop("protocol", "openai"),
            base_url=fields.pop("base_url", BASE_URL),
            api_key=fields.pop("api_key", API_KEY),
            default_model=fields.pop("default_model", "model-x"),
            **fields,
        )
        return (await self.providers.create(owner_id, data)).id

    async def usage_rows(self) -> list[LLMUsage]:
        async with self.db.read_session() as session:
            return list((await session.scalars(select(LLMUsage).order_by(LLMUsage.id))).all())


def make_stack(db: Database, settings: Settings, *, slot_wait_seconds: float = 0.0) -> AIStack:
    """Provider service, meter and LLM service on ``db`` with a scripted factory."""
    current = {"settings": settings}
    factory = FakeFactory(settings)
    box = make_secret_box(settings)
    meter = UsageMeter(db, lambda: current["settings"])
    providers = ProviderService(db, box, lambda: factory, lambda: current["settings"], meter)
    llm = LLMService(providers, meter, lambda: factory, slot_wait_seconds=slot_wait_seconds)
    return AIStack(settings=settings, db=db, box=box, factory=factory, meter=meter, providers=providers, llm=llm)


def as_json(value: Any) -> str:
    return json.dumps(value)
