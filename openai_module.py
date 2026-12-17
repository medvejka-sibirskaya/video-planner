"""One OpenAI-compatible client; all retries and parsing stay on our side."""
import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar
from urllib.parse import urlsplit

from pydantic import BaseModel, ValidationError

from reliability import Failure, Temporary, run_stage

M = TypeVar("M", bound=BaseModel)


class ModelClient:
    def __init__(self, complete: Callable[[str, str], str]) -> None:
        self.complete = complete

    @classmethod
    def from_env(cls) -> "ModelClient":
        from dotenv import load_dotenv
        from openai import APIConnectionError, APIStatusError, OpenAI

        load_dotenv(Path(__file__).with_name(".env"), override=False)
        key = os.getenv("OPENAI_API_KEY", "").strip()
        base = os.getenv("OPENAI_BASE_URL", "").strip()
        model = os.getenv("OPENAI_MODEL", "").strip()
        try:
            parsed = urlsplit(base)
            valid_base = (
                parsed.scheme == "https" and bool(parsed.hostname)
                and parsed.username is None and parsed.password is None
                and not parsed.query and not parsed.fragment
            )
        except ValueError:
            valid_base = False
        if not key or not valid_base or not model:
            raise Failure(
                "Настройка модели",
                "Укажи OPENAI_API_KEY, HTTPS OPENAI_BASE_URL и OPENAI_MODEL в .env.",
            )
        client = OpenAI(api_key=key, base_url=base, max_retries=0, timeout=30.0)

        def send(system: str, user: str) -> str:
            try:
                reply = client.chat.completions.create(
                    model=model,
                    messages=[
                        {"role": "system", "content": system},
                        {"role": "user", "content": user},
                    ],
                    max_tokens=2600,
                )
            except APIConnectionError:
                raise Temporary("Нет ответа от API модели.") from None
            except APIStatusError as exc:
                status = exc.status_code
                if status in {408, 429, 500, 502, 503, 504}:
                    raise Temporary(f"API модели временно недоступен (HTTP {status}).") from None
                if status in {401, 403}:
                    raise Failure("", "API не принял авторизацию.", "auth") from None
                if status == 404:
                    raise Failure("", "Не найден адрес API или модель (HTTP 404).") from None
                raise Failure("", f"API отклонил запрос (HTTP {status}).") from None
            if not reply.choices:
                raise Failure("", "Модель не вернула результат.", "format")
            return reply.choices[0].message.content or ""
        return cls(send)

    def json_call(
        self, step: str, run_id: str, prompt: str,
        payload: dict[str, object], schema: type[M],
    ) -> M:
        system = prompt + (
            "\nОтветь одним JSON-объектом, без Markdown. Схема: "
            + json.dumps(schema.model_json_schema(), ensure_ascii=False)
        )
        user = json.dumps(payload, ensure_ascii=False)

        def call() -> M:
            try:
                raw = self.complete(system, user)
            except Failure as exc:
                raise Failure(step, exc.reason, exc.code) from None
            raw = raw.strip()
            if raw.startswith("```json") and raw.endswith("```"):
                raw = raw[7:-3].strip()
            try:
                return schema.model_validate_json(raw)
            except ValidationError:
                raise Failure(
                    step, "Модель вернула ответ не по формату. Результат не принят.",
                    "format",
                ) from None
        return run_stage(step, run_id, call)
