from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_INSECURE = {"", "change-me", "dev-secret-change-me"}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    environment: Literal["development", "test", "staging", "production"] = "development"
    # Demo deployment: payment, voice-provider and server errors show a "this is a demo" contact message instead.
    demo_mode: bool = False
    demo_contact_email: str = "business@manima.co.in"
    demo_contact_phone: str = "+91 93912 67369"
    # Public test demo (needs DEMO_MODE too): one shared login and credit pool, no payments or account changes, and a
    # small call allowance per person (phone number, browser and network). See app/core/demo.py.
    demo_public: bool = False
    demo_call_seconds: int = 60  # longest demo call; also set the Sarvam runtime agent's max call duration to this
    demo_person_seconds: int = 60  # per phone number and per browser, ever
    demo_network_seconds_per_day: int = 120  # per IP address, per day (India time)
    app_name: str = "Kokila"
    public_base_url: str = "http://localhost:8000"
    frontend_url: str = "http://localhost:3000"

    database_url: str = "postgresql+psycopg://kokila:kokila@localhost:5432/kokila"
    redis_url: str = "redis://localhost:6379/0"

    jwt_secret: str = "dev-secret-change-me"
    access_token_ttl_minutes: int = 15
    refresh_token_ttl_days: int = 14
    # Fernet key (urlsafe base64, 32 bytes). Generate: python -c "from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())"
    encryption_key: str = "Zm9yLWRldmVsb3BtZW50LW9ubHktY2hhbmdlLW1lISE="
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:3000"])
    cookie_secure: bool = False

    # Voice
    voice_provider: Literal["mock", "retell", "kokila", "sarvam"] = "mock"
    retell_api_key: str = ""
    mock_webhook_secret: str = "mock-webhook-secret-dev"

    # Kokila Voice (India): our own engine. Plivo (India data region) carries the call, Pipecat runs the
    # conversation, Sarvam hears and speaks. The `voice` service serves the media WebSocket.
    plivo_auth_id: str = ""
    plivo_auth_token: str = ""
    plivo_api_base: str = "https://api.plivo.com/v1"
    sarvam_api_key: str = ""
    voice_engine_secret: str = ""  # signs engine events and media-stream tokens
    voice_engine_ws_url: str = ""  # public wss:// base of the voice service, e.g. wss://voice.example.com
    voice_engine_llm: Literal["sarvam", "openai"] = "sarvam"
    voice_engine_llm_model: str = ""  # default per LLM: sarvam-105b | gpt-4.1-mini
    voice_engine_tts_model: str = "bulbul:v3"

    # Sarvam hosted voice agents (VOICE_PROVIDER=sarvam): agents are built in Sarvam, Kokila places the calls and
    # receives every result. SARVAM_API_KEY above is reused. IDs come from the Sarvam dashboard.
    sarvam_api_base: str = "https://apps.sarvam.ai/api"
    sarvam_org_id: str = ""
    sarvam_workspace_id: str = ""
    sarvam_connection_id: str = ""  # Deploy > Phone Numbers > your telephony connection (e.g. Exotel)
    sarvam_webhook_secret: str = ""  # signing secret of the Kokila webhook saved in Sarvam (Settings > Webhooks)
    sarvam_webhook_id: str = ""  # that saved webhook's id: Sarvam then signs every delivery (else Kokila's tokened URL)
    # Manima's "Kokila runtime" agent in Sarvam: speaks whatever published Kokila agent a call is for.
    sarvam_runtime_app_id: str = ""
    sarvam_runtime_app_version: int = 0
    # Meta Lead Ads: Graph API version used to fetch lead details (per lead source page token)
    meta_graph_version: str = "v23.0"
    rate_limit_intake_per_minute: int = 120

    # Business Assistant LLM (explicit provider + model; no silent fallback)
    llm_provider: Literal["none", "openai", "anthropic"] = "none"
    llm_model: str = ""
    openai_api_key: str = ""
    anthropic_api_key: str = ""
    brave_api_key: str = ""  # web research (Brave Search API); research disabled when empty

    # Billing (Razorpay)
    razorpay_key_id: str = ""
    razorpay_key_secret: str = ""
    razorpay_webhook_secret: str = ""
    gst_rate_percent: int = 18

    # Google Calendar OAuth
    google_client_id: str = ""
    google_client_secret: str = ""
    google_redirect_uri: str = "http://localhost:8000/api/v1/integrations/google/callback"

    # Email
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = "no-reply@kokila.local"

    # Rate limits (requests per minute)
    rate_limit_auth_per_minute: int = 10
    rate_limit_webhook_per_minute: int = 600

    raw_event_retention_days: int = 30

    @field_validator("sarvam_runtime_app_version", mode="before")
    @classmethod
    def _blank_version(cls, v: object) -> object:
        return 0 if isinstance(v, str) and not v.strip() else v  # a blank line in .env means "not set yet"

    @model_validator(mode="after")
    def _validate_production(self) -> "Settings":
        if self.environment == "production":
            problems = []
            if self.jwt_secret in _INSECURE or len(self.jwt_secret) < 32:
                problems.append("JWT_SECRET must be a strong secret (>=32 chars)")
            if self.encryption_key == "Zm9yLWRldmVsb3BtZW50LW9ubHktY2hhbmdlLW1lISE=":
                problems.append("ENCRYPTION_KEY must be set")
            if self.voice_provider == "mock":
                problems.append("VOICE_PROVIDER=mock is not allowed in production")
            if self.voice_provider == "retell" and not self.retell_api_key:
                problems.append("RETELL_API_KEY is required when VOICE_PROVIDER=retell")
            if self.voice_provider == "kokila":
                problems += [f"{n} is required when VOICE_PROVIDER=kokila" for n in self.voice_engine_missing()]
                if len(self.voice_engine_secret) < 32:
                    problems.append("VOICE_ENGINE_SECRET must be at least 32 characters")
            if self.voice_provider == "sarvam":
                problems += [f"{n} is required when VOICE_PROVIDER=sarvam" for n in self.sarvam_missing()]
            if not self.cookie_secure:
                problems.append("COOKIE_SECURE must be true in production")
            if self.demo_mode:
                pass  # demo: test Razorpay keys (or none) and no SMTP are allowed; errors show the demo contact message
            elif not (self.razorpay_key_id and self.razorpay_key_secret and self.razorpay_webhook_secret):
                problems.append("RAZORPAY_KEY_ID, RAZORPAY_KEY_SECRET and RAZORPAY_WEBHOOK_SECRET are required in production")
            elif not self.razorpay_key_id.startswith("rzp_live_"):
                problems.append("RAZORPAY_KEY_ID must be a live key (rzp_live_...) in production; test keys take no real money")
            if not self.demo_mode and not self.smtp_host:
                problems.append("SMTP_HOST is required in production (password-reset emails)")
            if not self.demo_mode and (not self.smtp_from or self.smtp_from.endswith((".local", "@example.com"))):
                problems.append("SMTP_FROM must be a real sender address in production, e.g. no-reply@manima.co.in")
            if problems:
                raise ValueError("; ".join(problems))
        return self

    def voice_engine_missing(self) -> list[str]:
        """Names of settings the Kokila Voice engine still needs (empty = configured)."""
        need = {
            "PLIVO_AUTH_ID": self.plivo_auth_id,
            "PLIVO_AUTH_TOKEN": self.plivo_auth_token,
            "SARVAM_API_KEY": self.sarvam_api_key,
            "VOICE_ENGINE_SECRET": self.voice_engine_secret,
            "VOICE_ENGINE_WS_URL": self.voice_engine_ws_url,
        }
        if self.voice_engine_llm == "openai":
            need["OPENAI_API_KEY"] = self.openai_api_key
        return [k for k, v in need.items() if not v]

    def sarvam_missing(self) -> list[str]:
        """Names of settings Sarvam hosted agents still need (empty = configured)."""
        need = {
            "SARVAM_API_KEY": self.sarvam_api_key,
            "SARVAM_ORG_ID": self.sarvam_org_id,
            "SARVAM_WORKSPACE_ID": self.sarvam_workspace_id,
            "SARVAM_CONNECTION_ID": self.sarvam_connection_id,
            "SARVAM_WEBHOOK_SECRET": self.sarvam_webhook_secret,
            "SARVAM_RUNTIME_APP_ID": self.sarvam_runtime_app_id,
            "SARVAM_RUNTIME_APP_VERSION": self.sarvam_runtime_app_version,
        }
        return [k for k, v in need.items() if not v]

    @property
    def billing_configured(self) -> bool:
        return bool(self.razorpay_key_id and self.razorpay_key_secret and self.razorpay_webhook_secret)

    @property
    def payments_configured(self) -> bool:
        """Checkout works with the key pair alone; the webhook secret is only needed for the webhook endpoint."""
        return bool(self.razorpay_key_id and self.razorpay_key_secret)

    @property
    def google_configured(self) -> bool:
        return bool(self.google_client_id and self.google_client_secret)


@lru_cache
def get_settings() -> Settings:
    return Settings()
