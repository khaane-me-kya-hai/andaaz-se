from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_env: str = "development"
    aws_region: str = "us-east-1"
    aws_s3_bucket: str | None = None
    aws_dynamodb_table: str | None = None
    aws_bedrock_model_id: str | None = None

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
