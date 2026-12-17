"""Reproducible tests without spending API quota."""
import json
from pathlib import Path
from typing import cast

import pytest
from flask.testing import FlaskClient
from pydantic import ValidationError

from agent import build_plan, propose, revise_block
from app import create_app
from models import Block, Brief, Choice, Plan, Revision, Source
from openai_module import ModelClient
from reliability import Failure, Temporary, run_stage
from source_reader import check_url, extract

SOURCE = Source(
    url="https://www.python.org/about/", title="SEO-скоп",
    text="Инструмент проверяет сайт и показывает соответствие запросов страницам. " * 4,
)
T = {"method": "До и после", "tool": "Запись экрана", "reason": "Показать работу"}
CONCEPT = {
    "audience": "Владелец сайта", "goal": "Показать отчёт", "opening": "Готовый отчёт",
    "materials": ["Открыть отчёт"], "techniques": [T],
}
BRIEF = Brief.model_validate({
    "questions": ["Для кого ролик?"], "assumptions": ["Короткое демо"],
    "concepts": [CONCEPT | {"title": "Сразу результат"}, CONCEPT | {"title": "По шагам"}],
    "recommended": 0, "rationale": "Так легче увидеть пользу",
})
BLOCK = {
    "title": "Отчёт", "description": "Смотрим сопоставление", "say": "Вот запрос",
    "show": "Строку отчёта", "caption": "Запрос → страница", "techniques": ["До и после"],
}
PLAN = Plan.model_validate({"blocks": [
    BLOCK | {"kind": "intro"}, BLOCK | {"kind": "body"}, BLOCK | {"kind": "outro"}
]})


def test_retry_limit() -> None:
    calls: list[int] = []

    def op() -> None:
        calls.append(1)
        raise Temporary("Сервис не ответил.")

    with pytest.raises(Failure, match="Три повтора") as exc:
        run_stage("Чтение", "test", op, sleeper=lambda _: None)
    assert len(calls) == 4
    assert exc.value.step == "Чтение"


def test_recover_after_temporary_error() -> None:
    counts = iter([0, 1])

    def op() -> str:
        if not next(counts):
            raise Temporary("Модель временно недоступна.")
        return "ok"

    assert run_stage("План", "test", op, sleeper=lambda _: None) == "ok"


def test_permanent_is_not_retried() -> None:
    calls: list[int] = []

    def op() -> None:
        calls.append(1)
        raise Failure("Подключение", "Ключ отклонён.")

    with pytest.raises(Failure):
        run_stage("Подключение", "test", op, sleeper=lambda _: None)
    assert len(calls) == 1


def test_source_extraction() -> None:
    body = "Читаемый текст о продукте. " * 12
    source = extract(
        f"<nav>Не включать</nav><main><h1>Тема</h1><p>{body}</p></main><footer>Подвал</footer>"
        .encode(),
        SOURCE.url,
        "utf-8",
    )
    assert source.title == "Тема"
    assert "Не включать" not in source.text and "Подвал" not in source.text


def test_short_page_rejected() -> None:
    with pytest.raises(Failure, match="недостаточно"):
        extract(b"<main>short</main>", SOURCE.url)


def test_url_policy() -> None:
    other = "https://example.com/article?lang=ru#top"
    assert check_url(other, lambda _: ["8.8.8.8"]) == (
        "example.com", "8.8.8.8", "/article?lang=ru",
    )
    with pytest.raises(Failure):
        check_url(other, lambda _: ["8.8.8.8", "192.168.1.1"])
    with pytest.raises(Failure):
        check_url(other, lambda _: ["224.0.0.1"])
    with pytest.raises(Failure):
        check_url("https://example.com:8443", lambda _: ["8.8.8.8"])


def test_bad_structure() -> None:
    with pytest.raises(ValidationError):
        Plan.model_validate({"blocks": [BLOCK | {"kind": "body"}] * 3})


def test_invalid_model_json() -> None:
    with pytest.raises(Failure, match="не по формату") as exc:
        propose(ModelClient(lambda _s, _u: "не JSON"), SOURCE, "test")
    assert exc.value.step == "Выбор идеи и методов"


def test_mixed_concepts_pass_to_model() -> None:
    def fake(system: str, user: str) -> str:
        assert "Второй этап" in system
        data = cast(dict[str, object], json.loads(user))
        assert data["direction"] == "Соедини варианты"
        concepts = cast(list[dict[str, object]], data["concepts"])
        assert [c["title"] for c in concepts] == ["Сразу результат", "По шагам"]
        return PLAN.model_dump_json()

    choice = Choice(source=SOURCE, brief=BRIEF, selected=[0, 1], direction="Соедини варианты")
    assert build_plan(ModelClient(fake), choice, "test") == PLAN


def test_unsupported_method_rejected() -> None:
    changed = PLAN.model_copy(deep=True)
    changed.blocks[0].techniques = ["Не согласовано"]
    with pytest.raises(Failure, match="вне выбранных"):
        build_plan(
            ModelClient(lambda _s, _u: changed.model_dump_json()),
            Choice(source=SOURCE, brief=BRIEF), "test",
        )


def test_only_one_block_changes() -> None:
    changed = Block.model_validate(BLOCK | {"kind": "body", "title": "Новая середина"})
    revised = revise_block(
        ModelClient(lambda _s, _u: changed.model_dump_json()),
        Revision(choice=Choice(source=SOURCE, brief=BRIEF), plan=PLAN,
                 index=1, feedback="Покажи пример"),
        "test",
    )
    assert revised.blocks == [PLAN.blocks[0], changed, PLAN.blocks[2]]
    assert PLAN.blocks[1].title == "Отчёт"


@pytest.fixture
def browser() -> FlaskClient:
    def fake(system: str, _user: str) -> str:
        if "Первый этап" in system:
            return BRIEF.model_dump_json()
        if "Перепиши ровно" in system:
            return Block.model_validate(BLOCK | {
                "kind": "intro", "title": "Новое начало",
            }).model_dump_json()
        return PLAN.model_dump_json()

    return create_app(
        lambda: ModelClient(fake), lambda u, _r: SOURCE.model_copy(update={"url": u})
    ).test_client()


def test_web_end_to_end(browser: FlaskClient) -> None:
    home = browser.get("/")
    assert home.status_code == 200 and b"source-form" in home.data
    assert "frame-ancestors 'none'" in home.headers["Content-Security-Policy"]
    response = browser.post("/api/start", json={"url": "https://example.org/article"})
    assert response.status_code == 200
    start = response.get_json()
    assert start["source"]["url"] == "https://example.org/article"
    assert start["brief"]["questions"] == ["Для кого ролик?"]
    response = browser.post("/api/refine", json={
        "source": start["source"], "answers": "Владелец сайта",
    })
    choice = {"source": start["source"], "brief": response.get_json(), "selected": []}
    response = browser.post("/api/plan", json=choice)
    assert response.status_code == 200
    response = browser.post("/api/revise", json={
        "choice": choice, "plan": response.get_json(), "index": 0, "feedback": "Крупнее"
    })
    assert response.status_code == 200
    assert response.get_json()["blocks"][0]["title"] == "Новое начало"
    assert response.get_json()["blocks"][1] == PLAN.blocks[1].model_dump()


def test_foreign_origins_and_invalid_requests_rejected(browser: FlaskClient) -> None:
    bad = browser.post("/api/start", json={"url": SOURCE.url},
                       headers={"Origin": "https://example.org"})
    assert bad.status_code == 422
    assert browser.post("/api/start", json={}).status_code == 400
    assert browser.get("/", headers={"Host": "example.org"}).status_code == 400


def test_env_not_packed() -> None:
    rules = Path(".gitignore").read_text()
    assert "\n.env\n" in "\n" + rules
    assert "\n.env\n" in "\n" + Path(".dockerignore").read_text()
