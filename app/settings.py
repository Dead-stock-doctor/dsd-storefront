"""Settings for storefront, read from the environment (see .env.example)."""
from urllib.parse import urlsplit

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from dsd_common.secrets import load_key_vault

load_key_vault()  # D52: secrets from Azure Key Vault when AZURE_KEYVAULT_URL is set, else .env


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    env: str = "dev"
    log_level: str = "INFO"
    database_url: str = "postgresql+asyncpg://dsd:dsd@db:5432/dsd"
    inventory_url: str = "http://inventory:8002"
    b2b_agent_url: str = "http://b2b_agent:8204"  # D69: the agent decides how far to give way; empty: fixed schedule
    azure_openai_endpoint: str = ""
    azure_openai_api_key: str = ""
    azure_openai_api_version: str = ""
    azure_openai_chat_mini: str = "gpt-4.1-mini"
    agent_temperature: float = 0.2
    store_timezone: str = "Asia/Kolkata"  # the clock the two business windows follow
    bulk_discount: float = Field(default=0.08, ge=0, lt=1)  # a full pack against single units
    max_deal_cut: float = Field(default=0.35, ge=0, lt=1)  # the negotiator's deepest cut off the shelf price
    add_on_discount: float = Field(default=0.25, ge=0, lt=1)  # the basket's low-price extra, off the shelf price
    add_on_within_hours: float = Field(default=24, gt=0)  # only food this close to its date is offered
    below_cost_within_hours: float = 6  # the same rule as the orchestrator's guardrails

    @field_validator("azure_openai_endpoint")
    @classmethod
    def _resource_url(cls, v: str) -> str:
        """LangChain wants the bare resource URL; accept the portal's '.../openai/v1' form too."""
        u = urlsplit(v.strip())
        return f"{u.scheme}://{u.netloc}/" if u.scheme and u.netloc else v.strip()


settings = Settings()
