"""The state the daily CI run and the lookup worker start from, kept in a private Supabase
Storage bucket ("snapshots").

  tripwire snapshot:push   pack the database + the small caches, upload
  tripwire snapshot:pull   download and unpack (CI before the run; the worker at start)

What's packed: data/tripwire.duckdb (companies, signals, imports, labels; no people) and the
caches that make a run cheap: Claude answers (llm), 10-K facts, robots files, Wikidata. The big
HTTP caches (SEC documents, pages) stay out; they're refetched under the rate limits. The bucket
is private: only the service role key can read or write it.
"""

from __future__ import annotations

import tarfile
from pathlib import Path

import httpx

from tripwire.settings import CACHE_DIR, DATA_DIR, DB_PATH, get_settings

BUCKET = "snapshots"
NAME = "latest.tar.gz"
CACHE_PARTS = ("llm", "tenk_facts_v3", "tenk_lending_v1", "robots", "wikidata")
LOCAL = DATA_DIR / "snapshot.tar.gz"


def _auth() -> tuple[str, dict]:
    s = get_settings()
    if not s.supabase_url or not s.supabase_service_role_key:
        raise RuntimeError(
            "SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set (see .env.example)"
        )
    from tripwire.publish import auth_headers

    if not s.supabase_url.startswith("https://"):
        raise RuntimeError("SUPABASE_URL must be the project's https:// URL")
    return s.supabase_url.rstrip("/"), auth_headers(s.supabase_service_role_key.get_secret_value())


def pack(path: Path = LOCAL) -> Path:
    with tarfile.open(path, "w:gz") as tar:
        tar.add(DB_PATH, arcname="tripwire.duckdb")
        for part in CACHE_PARTS:
            d = CACHE_DIR / part
            if d.exists():
                tar.add(d, arcname=f"cache/{part}")
    return path


def _safe_members(tar: tarfile.TarFile):
    """Only plain files and folders under the expected names (no links, no ../ paths)."""
    for m in tar.getmembers():
        parts = Path(m.name).parts
        ok_name = m.name == "tripwire.duckdb" or (parts and parts[0] == "cache" and len(parts) > 1
                                                  and parts[1] in CACHE_PARTS)  # fmt: skip
        if ok_name and ".." not in parts and (m.isfile() or m.isdir()):
            yield m


def unpack(path: Path = LOCAL) -> None:
    with tarfile.open(path, "r:gz") as tar:
        for m in _safe_members(tar):
            dest = DB_PATH if m.name == "tripwire.duckdb" else DATA_DIR / m.name
            if m.isdir():
                dest.mkdir(parents=True, exist_ok=True)
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            src = tar.extractfile(m)
            if src is not None:
                dest.write_bytes(src.read())


def push() -> int:
    url, headers = _auth()
    path = pack()
    r = httpx.post(f"{url}/storage/v1/object/{BUCKET}/{NAME}", content=path.read_bytes(),
                   headers={**headers, "Content-Type": "application/gzip", "x-upsert": "true"}, timeout=300)  # fmt: skip
    if r.status_code >= 300:
        raise RuntimeError(f"snapshot upload failed: HTTP {r.status_code} {r.text[:200]}")
    return path.stat().st_size


def pull() -> int:
    url, headers = _auth()
    r = httpx.get(f"{url}/storage/v1/object/{BUCKET}/{NAME}", headers=headers, timeout=300)
    if r.status_code >= 300:
        raise RuntimeError(f"snapshot download failed: HTTP {r.status_code} {r.text[:200]}")
    LOCAL.parent.mkdir(parents=True, exist_ok=True)
    LOCAL.write_bytes(r.content)
    unpack()
    return len(r.content)
