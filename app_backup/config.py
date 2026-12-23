from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    database_url: str
    jwt_secret: str
    webhook_secret: str = "whsec_aiopen_r2_test"
    enable_eval: bool = False
    jwt_expire_minutes: int = 60 * 24
    model_config = {"env_file": ".env", "extra": "ignore"}


settings = Settings()
