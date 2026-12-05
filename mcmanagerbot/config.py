"""Runtime configuration (environment / .env file)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def parse_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        out[k.strip()] = v
    return out


@dataclass(frozen=True)
class Config:
    bot_token: str
    owner_id: int | None
    claim_code: str | None
    db_path: Path
    backup_dir: Path
    timezone: str
    log_level: str
    secret_key: str | None = None   # encrypts stored secrets (GitHub token); default: a key file by the DB


def load_config(env_file: str | Path | None = None) -> Config:
    path = Path(env_file or os.environ.get("MCMANAGERBOT_ENV", ".env"))
    for k, v in parse_env_file(path).items():
        os.environ.setdefault(k, v)

    token = os.environ.get("BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit("BOT_TOKEN is not set (see .env.example)")
    owner = os.environ.get("OWNER_ID", "").strip()
    data_dir = Path(os.environ.get("DATA_DIR", "data"))
    return Config(
        bot_token=token,
        owner_id=int(owner) if owner.isdecimal() and int(owner) > 0 else None,
        claim_code=os.environ.get("CLAIM_CODE", "").strip() or None,
        db_path=Path(os.environ.get("DB_PATH", str(data_dir / "mcmanagerbot.db"))),
        backup_dir=Path(os.environ.get("BACKUP_DIR", str(data_dir / "backups"))),
        timezone=os.environ.get("TZ_NAME", "Asia/Tehran"),
        log_level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        secret_key=os.environ.get("SECRET_KEY", "").strip() or None,
    )
