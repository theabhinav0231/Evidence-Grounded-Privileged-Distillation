"""Deterministic token filling for templates (`{{name}}` -> value)."""

from __future__ import annotations

import re

TOKEN_RE = re.compile(r"\{\{([a-z0-9_]+)\}\}")


class MissingToken(KeyError):
    pass


def fill(text: str, mapping: dict[str, object]) -> str:
    def repl(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in mapping:
            raise MissingToken(f"template token {key!r} is not defined")
        return str(mapping[key])

    return TOKEN_RE.sub(repl, text)


def skin_vars(skin) -> dict[str, object]:
    data = {
        "key": skin.key,
        "service": skin.service,
        "domain": skin.domain,
        "resource": skin.resource,
        "resource_one": skin.resource_one,
        "port": skin.public_port,
        "alt_port": skin.public_port + 1,
        "alt_backend": (skin.backend_port or 0) + 1,
        "backend_port": skin.backend_port,
        "cfg": skin.config_path,
        "cfg_name": skin.config_name,
        "env_name": skin.env_path.rsplit("/", 1)[-1],
        "env": skin.env_path,
        "data": skin.data_dir,
        "db": skin.db_path,
        "logs": skin.log_dir,
        "log": skin.log_path,
        "static": skin.static_dir,
        "proxy_conf": skin.proxy_conf,
    }
    data.update(skin.extra)
    return data
