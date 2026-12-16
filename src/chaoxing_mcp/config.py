"""Environment-driven settings for chaoxing_mcp."""

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _default_font_table() -> Path | None:
    raw = os.environ.get("CHAOXING_FONT_TABLE", "").strip()
    if raw:
        return Path(raw)
    candidate = ROOT / ".chaoxing" / "font_table.json"
    return candidate if candidate.is_file() else None


def _default_font_ref() -> Path | None:
    raw = os.environ.get("CHAOXING_FONT_FILE", "").strip()
    return Path(raw) if raw else None


@dataclass
class Settings:
    cookie_file: Path = field(
        default_factory=lambda: Path(
            os.environ.get(
                "CHAOXING_COOKIE_FILE", str(ROOT / ".chaoxing" / "cookies.json")
            )
        )
    )
    download_dir: Path = field(
        default_factory=lambda: Path(
            os.environ.get("CHAOXING_DOWNLOAD_DIR", str(ROOT / "downloads"))
        )
    )
    max_bytes: int = field(
        default_factory=lambda: (
            int(os.environ.get("CHAOXING_MAX_FILE_MB", "512")) * 1024 * 1024
        )
    )
    request_delay_ms: int = field(
        default_factory=lambda: int(os.environ.get("CHAOXING_REQUEST_DELAY_MS", "250"))
    )
    allowed_domains: tuple[str, ...] = field(
        default_factory=lambda: (
            "chaoxing.com",
            "chaoxing.com.cn",
            "d0.cldisk.com",
            *filter(
                None,
                (
                    s.strip().lower()
                    for s in os.environ.get("CHAOXING_EXTRA_DOMAINS", "").split(",")
                ),
            ),
        )
    )
    font_table_file: Path | None = field(default_factory=_default_font_table)
    font_ref_file: Path | None = field(default_factory=_default_font_ref)

    def __post_init__(self):
        if self.max_bytes <= 0:
            raise ValueError("CHAOXING_MAX_FILE_MB must be positive")
        if self.request_delay_ms < 0:
            raise ValueError("CHAOXING_REQUEST_DELAY_MS must be non-negative")
