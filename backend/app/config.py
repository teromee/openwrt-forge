from __future__ import annotations

import os
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="FORGE_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    data_dir: Path = Path("./data")
    database_url: str | None = None
    asu_base_url: str = "https://sysupgrade.openwrt.org"
    toh_json_url: str = "https://openwrt.org/toh.json"
    openwrt_downloads_url: str = "https://downloads.openwrt.org"
    cache_ttl_seconds: int = 86400
    hil_bridge_url: str = "http://host.docker.internal:8003"
    hil_bridge_token: str = ""
    hil_image_callback_url: str = "http://127.0.0.1:8000"
    qemu_runner_url: str = "http://qemu-runner:8001"
    qemu_webui_url: str = "http://localhost:8085"
    qemu_boot_timeout_sec: int = 180
    agent_dir: Path | None = None
    max_asu_defaults_bytes: int = 20480
    operator_api_key: str = ""
    require_operator_auth: bool = False
    log_level: str = "INFO"

    @property
    def effective_operator_api_key(self) -> str:
        return (self.operator_api_key or os.environ.get("FORGE_API_KEY", "")).strip()

    @property
    def resolved_agent_dir(self) -> Path:
        if self.agent_dir is not None:
            return self.agent_dir
        # Default to monorepo sibling ../agent (or /app/agent inside Docker)
        local_candidate = Path(__file__).resolve().parents[2] / "agent"
        if local_candidate.exists():
            return local_candidate
        return Path(__file__).resolve().parents[1] / "agent"

    @property
    def resolved_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        db_path = self.data_dir.resolve() / "forge.db"
        return f"sqlite:///{db_path.as_posix()}"

    @property
    def toh_cache_path(self) -> Path:
        return self.data_dir / "cache" / "toh.json"

    @property
    def asu_cache_dir(self) -> Path:
        return self.data_dir / "cache" / "asu"

    @property
    def app_settings_path(self) -> Path:
        return self.data_dir / "app_settings.json"

    @property
    def local_mirror_dir(self) -> Path:
        override = os.environ.get("FORGE_LOCAL_MIRROR_DIR", "").strip()
        if override:
            return Path(override)
        return self.data_dir / "local-mirror"

    @property
    def local_toh_db_path(self) -> Path:
        override = os.environ.get("FORGE_LOCAL_TOH_DB_PATH", "").strip()
        if override:
            return Path(override)
        return self.local_mirror_dir / "toh.json"

    @property
    def builds_dir(self) -> Path:
        return self.data_dir / "builds"

    @property
    def qemu_logs_dir(self) -> Path:
        return self.data_dir / "qemu-logs"

    @property
    def hil_logs_dir(self) -> Path:
        return self.data_dir / "hil-logs"

    def ensure_dirs(self) -> None:
        for directory in (
            self.data_dir,
            self.data_dir / "cache",
            self.asu_cache_dir,
            self.local_mirror_dir,
            self.builds_dir,
            self.qemu_logs_dir,
            self.hil_logs_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)


settings = Settings()
