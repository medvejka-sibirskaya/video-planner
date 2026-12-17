"""Loopback-only interface for the video planner."""
from collections.abc import Callable
from functools import wraps
from pathlib import Path
from uuid import uuid4

from flask import Flask, Response, jsonify, request
from pydantic import ValidationError

from agent import build_plan, propose, revise_block
from models import Choice, Refine, Revision, Source, Start
from openai_module import ModelClient
from reliability import Failure, configure_logs
from source_reader import load_source


def create_app(
    client: Callable[[], ModelClient] = ModelClient.from_env,
    loader: Callable[[str, str], Source] = load_source,
) -> Flask:
    app = Flask(__name__, static_folder="static")
    app.config.update(
        MAX_CONTENT_LENGTH=96_000, TRUSTED_HOSTS=["127.0.0.1", "localhost"]
    )

    @app.after_request
    def headers(response: Response) -> Response:
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.errorhandler(Failure)
    def failed(exc: Failure) -> tuple[Response, int]:
        status = 503 if exc.code == "exhausted" else 422
        return jsonify(step=exc.step, error=exc.reason), status

    @app.errorhandler(ValidationError)
    def invalid(_exc: ValidationError) -> tuple[Response, int]:
        return jsonify(step="Входные данные", error="Проверь ссылку и поля формы."), 400

    def json_only(func: Callable[[], Response]) -> Callable[[], Response]:
        @wraps(func)
        def wrapper() -> Response:
            origin = request.headers.get("Origin")
            if not request.is_json or (
                origin and origin not in {"http://127.0.0.1:8782", "http://localhost:8782"}
            ):
                raise Failure("Входные данные", "Запрос не с локальной страницы.")
            return func()
        return wrapper

    def run_id() -> str:
        value = request.headers.get("X-Run-ID", "")
        if len(value) == 12 and all(c in "0123456789abcdef" for c in value):
            return value
        return uuid4().hex[:12]

    @app.get("/")
    def index() -> Response:
        return app.send_static_file("index.html")

    @app.post("/api/start")
    @json_only
    def start() -> Response:
        data = Start.model_validate(request.get_json())
        rid = run_id()
        model = client()
        source = loader(data.url, rid)
        brief = propose(model, source, rid)
        return jsonify(source=source.model_dump(), brief=brief.model_dump(), run_id=rid)

    @app.post("/api/refine")
    @json_only
    def refine() -> Response:
        item = Refine.model_validate(request.get_json())
        brief = propose(client(), item.source, run_id(), item.answers)
        return jsonify(brief.model_dump())

    @app.post("/api/plan")
    @json_only
    def plan() -> Response:
        item = Choice.model_validate(request.get_json())
        return jsonify(build_plan(client(), item, run_id()).model_dump())

    @app.post("/api/revise")
    @json_only
    def revise() -> Response:
        item = Revision.model_validate(request.get_json())
        return jsonify(revise_block(client(), item, run_id()).model_dump())

    return app


if __name__ == "__main__":
    configure_logs(Path(__file__).with_name("logs") / "video_planner.log")
    create_app().run(host="127.0.0.1", port=8782, debug=False)
