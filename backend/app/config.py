from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    app_env: str = "development"
    allow_unauthenticated_ops: bool = False
    allow_open_ops_demo: bool = False
    allow_open_chat_demo: bool = False
    enable_ndr_polling: bool = False
    ndr_poll_interval_seconds: int = 60
    ndr_poll_max_per_cycle: int = 5
    database_url: str = "sqlite:///./doorstep.db"
    enable_eval_hooks: bool = True

    tms_base_url: str = "https://d2fx6o52qv8n2b.cloudfront.net"
    tms_api_key: str = ""

    gemini_api_key: str = ""
    groq_api_key: str = ""
    ops_api_key: str = ""
    chat_api_key: str = ""
    chat_token_secret: str = ""

    reminder_delay_seconds: int = 900

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()