import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

log = logging.getLogger("kokila.errors")

# Machine-facing routes (provider webhooks, the public agent-tool API, the voice engine) keep their exact errors:
# the caller is a program, and a voice agent must never read a sales message out to a customer.
_MACHINE_PREFIXES = ("/api/v1/webhooks", "/api/v1/public", "/api/v1/voice-engine", "/api/v1/intake")
# Codes that mean "a paid or external service could not do this" rather than "you typed something wrong".
_DEMO_CODES = {
    "provider_error",
    "payment_provider_error",
    "payment_provider_auth",
    "not_configured",
    "minutes_exhausted",
    "subscription_inactive",
    "insufficient_credits",
    "entitlement_exceeded",
    "amount_mismatch",
    "connector_error",
    "connector_unreachable",
    "llm_unavailable",
    "llm_not_configured",
    "research_unavailable",
    "research_not_configured",
    "plan_missing",
}
_PAYMENT_PREFIXES = ("/api/v1/billing",)  # includes /billing/credits
# Public demo: "you have run out" codes become the shared-pool message with Manima's contact details.
_POOL_CODES = {"insufficient_credits", "minutes_exhausted", "entitlement_exceeded", "subscription_inactive", "plan_missing"}


def demo_message() -> str:
    from app.core.config import get_settings

    s = get_settings()
    return (
        "This is a demo version of Kokila, so this action is not available here. "
        f"For the full application, contact {s.demo_contact_email} or call the Kokila team on {s.demo_contact_phone}."
    )


def demo_contact() -> dict:
    from app.core.config import get_settings

    s = get_settings()
    return {"email": s.demo_contact_email, "phone": s.demo_contact_phone}


def _demo_applies(path: str, status: int, code: str) -> bool:
    from app.core.config import get_settings

    if not get_settings().demo_mode or path.startswith(_MACHINE_PREFIXES):
        return False
    if status >= 500 or status == 402 or code in _DEMO_CODES:
        return True
    return path.startswith(_PAYMENT_PREFIXES) and status not in (401, 403, 404, 422)


def _error_body(code: str, message: str, demo: bool) -> dict:
    body: dict = {"code": code, "message": message}
    if demo:
        body["demo"] = demo_contact()
    return {"error": body}


class AppError(Exception):
    status_code = 400
    code = "bad_request"

    def __init__(self, message: str, *, code: str | None = None, status_code: int | None = None):
        super().__init__(message)
        self.message = message
        if code:
            self.code = code
        if status_code:
            self.status_code = status_code


class NotFound(AppError):
    status_code = 404
    code = "not_found"


class Forbidden(AppError):
    status_code = 403
    code = "forbidden"


class Unauthorized(AppError):
    status_code = 401
    code = "unauthorized"


class Conflict(AppError):
    status_code = 409
    code = "conflict"


class PaymentRequired(AppError):
    status_code = 402
    code = "entitlement_exceeded"


class ServiceUnavailable(AppError):
    status_code = 503
    code = "not_configured"


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _app_error(request: Request, exc: AppError) -> JSONResponse:
        from app.core.demo import is_public_demo, pool_empty_message

        if is_public_demo() and exc.code in _POOL_CODES and not request.url.path.startswith(_MACHINE_PREFIXES):
            log.warning("public demo pool empty on %s: %s %s", request.url.path, exc.code, exc.message)
            return JSONResponse(
                status_code=403,
                content=_error_body("demo_credits_exhausted", pool_empty_message(), True),
                headers={"x-kokila-error-code": "demo_credits_exhausted"},
            )
        demo = _demo_applies(request.url.path, exc.status_code, exc.code)
        if demo:
            log.warning("demo mode hid error on %s: %s %s", request.url.path, exc.code, exc.message)
        message = demo_message() if demo else exc.message
        return JSONResponse(status_code=exc.status_code, content=_error_body(exc.code, message, demo), headers={"x-kokila-error-code": exc.code})

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled error on %s %s", request.method, request.url.path)
        demo = _demo_applies(request.url.path, 500, "internal_error")
        message = demo_message() if demo else "Something went wrong on our side. Please try again."
        return JSONResponse(status_code=500, content=_error_body("internal_error", message, demo))

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        details = [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()]
        return JSONResponse(
            status_code=422,
            content={"error": {"code": "validation_error", "message": "Invalid request", "details": details}},
        )
