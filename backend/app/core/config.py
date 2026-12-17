from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_env: str = "development"
    aws_region: str = "ap-southeast-2"
    aws_profile: str | None = None
    aws_s3_bucket: str | None = None
    aws_s3_presigned_url_expiry_seconds: int = Field(default=900, ge=1, le=604800)
    aws_s3_max_video_upload_bytes: int = Field(default=524_288_000, ge=1)
    aws_transcribe_poll_interval_seconds: float = Field(default=5, gt=0)
    aws_transcribe_timeout_seconds: float = Field(default=900, gt=0)
    aws_transcribe_max_audio_duration_seconds: float = Field(default=300, gt=0)
    aws_dynamodb_table: str | None = None
    aws_bedrock_model_id: str | None = None

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
