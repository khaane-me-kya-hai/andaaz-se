from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_env: str = "development"
    api_token_hashes: dict[str, str] = Field(default_factory=dict)
    api_reviewer_grants: dict[str, dict[str, str]] = Field(default_factory=dict)
    api_processing_slots: int = Field(default=1, ge=1, le=8)
    aws_region: str = "ap-southeast-2"
    aws_profile: str | None = None
    aws_s3_bucket: str | None = None
    aws_s3_presigned_url_expiry_seconds: int = Field(default=900, ge=1, le=604800)
    aws_s3_max_video_upload_bytes: int = Field(default=524_288_000, ge=1)
    aws_transcribe_poll_interval_seconds: float = Field(default=5, gt=0)
    aws_transcribe_timeout_seconds: float = Field(default=900, gt=0)
    aws_transcribe_max_audio_duration_seconds: float = Field(default=300, gt=0)
    aws_dynamodb_table: str | None = None
    aws_bedrock_region: str = "ap-southeast-2"
    aws_bedrock_profile: str | None = None
    aws_bedrock_role_arn: str | None = None
    aws_bedrock_role_external_id: str | None = None
    aws_bedrock_role_session_name: str = "AndaazSeBedrockVision"
    aws_bedrock_model_id: str = "amazon.nova-lite-v1:0"
    aws_bedrock_max_frames: int = Field(default=30, ge=1, le=30)
    aws_bedrock_batch_size: int = Field(default=4, ge=1, le=5)
    aws_bedrock_max_output_tokens: int = Field(default=1200, ge=64, le=4096)
    aws_bedrock_max_requests: int = Field(default=10, ge=1, le=30)
    aws_bedrock_max_retries: int = Field(default=2, ge=0, le=3)
    aws_bedrock_timeout_seconds: float = Field(default=60, gt=0, le=300)

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
