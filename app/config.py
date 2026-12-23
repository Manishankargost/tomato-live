from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    database_url: str
    jwt_secret: str
    webhook_secret: str = "whsec_aiopen_r2_test"
    enable_eval: bool = False
    jwt_expire_minutes: int = 60 * 24

    run_worker: bool = True
    offer_ttl_seconds: int = 30
    dispatch_radius_km: float = 5.0
    rider_offline_seconds: int = 60
    avg_speed_kmh: float = 20.0

    admin_email: str = ""
    admin_password: str = ""

    anthropic_api_key: str = ""
    anthropic_model: str = "claude-sonnet-5-6"

    model_config = {"env_file": ".env", "extra": "ignore"}


settings = Settings()
