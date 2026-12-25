from pathlib import Path
from typing import Literal
from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    app_name: str = "Dharmik Foods API"
    google_client_id: str = ""
    google_maps_api_key: SecretStr = SecretStr("")
    razorpay_key_id: str = ""
    razorpay_key_secret: SecretStr = SecretStr("")
    razorpay_webhook_secret: SecretStr = SecretStr("")
    # Optional courier booking and tracking through Shiprocket (an API user, not the main login).
    shiprocket_email: str = ""
    shiprocket_password: SecretStr = SecretStr("")
    shiprocket_pickup_location: str = ""
    shiprocket_webhook_token: SecretStr = SecretStr("")
    shipping_default_weight_kg: float = Field(default=0.5, gt=0, le=50)
    shipping_default_length_cm: int = Field(default=20, ge=1, le=200)
    shipping_default_breadth_cm: int = Field(default=15, ge=1, le=200)
    shipping_default_height_cm: int = Field(default=10, ge=1, le=200)
    whatsapp_access_token: SecretStr = SecretStr("")
    whatsapp_phone_number_id: str = Field(default="", pattern=r"^[0-9]*$")
    whatsapp_otp_template: str = Field(default="", pattern=r"^[a-z0-9_]*$")
    whatsapp_template_language: str = "en_US"
    whatsapp_graph_version: str = Field(default="v27.0", pattern=r"^v[0-9]+\.[0-9]+$")
    whatsapp_otp_secret: SecretStr = SecretStr("")
    # Optional Meta-approved templates for opted-in customers: abandoned-cart and regular-order reminders.
    # Each takes three body parameters and an optional URL button; see README "Customer retention".
    whatsapp_cart_template: str = Field(default="", pattern=r"^[a-z0-9_]*$")
    whatsapp_repeat_template: str = Field(default="", pattern=r"^[a-z0-9_]*$")
    # Optional approved template for "Tell me when it's back": one body parameter (the product name).
    whatsapp_restock_template: str = Field(default="", pattern=r"^[a-z0-9_]*$")
    # Order confirmation emails (any SMTP provider). Off until SMTP_HOST, EMAIL_FROM and STOREFRONT_URL are set.
    smtp_host: str = ""
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username: str = ""
    smtp_password: SecretStr = SecretStr("")
    email_from: str = Field(default="", pattern=r"^([^@\s<>]+@[^@\s<>]+\.[^@\s<>]+)?$")
    email_reply_to: str = Field(default="", pattern=r"^([^@\s<>]+@[^@\s<>]+\.[^@\s<>]+)?$")
    # The storefront's public address, for links in emails.
    storefront_url: str = ""
    google_client_secret: SecretStr = SecretStr("")
    google_redirect_uri: str = "http://localhost:3000/api/auth/google/callback"
    media_storage: Literal["local", "azure"] = "local"
    azure_storage_connection_string: SecretStr = SecretStr("")
    azure_media_container: str = Field(default="dharmik-foods-media", pattern=r"^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")
    azure_media_public_base_url: str = ""
    cors_origins: list[str] = ["http://localhost:3000", "http://localhost:3001"]
    warehouse_api_key: str = ""
    database_backend: Literal["mongodb", "sqlite"] = "mongodb"
    mongodb_uri: SecretStr = SecretStr("")
    database_name: str = Field(default="DharmicFoods", pattern=r"^DharmicFoods$")
    mongo_collection_prefix: str = Field(default="", pattern=r"^(qa_[a-f0-9]{12}_)?$")
    database_path: str = str(Path(__file__).resolve().parents[2] / "storage" / "dm.sqlite3")
    # Remote MCP endpoint for partner agents (served at /mcp). The public URL is
    # advertised to clients as the protected resource and must be HTTPS in production.
    remote_mcp_enabled: bool = True
    public_api_url: str = "http://localhost:8000"
    # Partner OAuth: offer "Sign in with Google" on the connector sign-in page. Needs
    # <PUBLIC_API_URL>/oauth/partner/google/callback added to the Google OAuth client.
    partner_google_sign_in: bool = False
    # Apps may only register OAuth redirects on these HTTPS hosts (and their subdomains), or on
    # localhost for desktop agents. Comma-separated.
    partner_oauth_redirect_hosts: str = "claude.ai,claude.com,chatgpt.com,chat.openai.com,openai.com"
    # Optional: the storefront's on-demand revalidation hook, so warehouse and partner
    # changes appear on the store immediately rather than within its 60-second cache.
    storefront_revalidate_url: str = ""
    storefront_revalidate_secret: SecretStr = SecretStr("")
    model_config = SettingsConfigDict(env_file=Path(__file__).resolve().parents[2] / ".env", extra="ignore")

    @field_validator("azure_media_public_base_url")
    @classmethod
    def public_media_url(cls, value):
        from urllib.parse import urlsplit
        if not value:
            return value
        parsed = urlsplit(value)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or any(c.isspace() for c in value):
            raise ValueError("Azure public media base must be HTTPS without credentials, query parameters or SAS tokens")
        return value.rstrip("/")

    @field_validator("public_api_url", "storefront_revalidate_url", "storefront_url")
    @classmethod
    def plain_url(cls, value):
        from urllib.parse import urlsplit
        if not value:
            return value
        parsed = urlsplit(value)
        local = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        if (not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment
                or any(c.isspace() for c in value) or not (parsed.scheme == "https" or (parsed.scheme == "http" and local))):
            raise ValueError("Use an HTTPS URL (or local HTTP) without credentials or query parameters")
        return value.rstrip("/")

settings = Settings()
