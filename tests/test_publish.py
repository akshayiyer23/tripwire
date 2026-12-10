"""Stage 10: publish and snapshots, on made-up data. No network, no real database."""

import io
import re
import tarfile
from pathlib import Path

import duckdb
import pytest

from tripwire import publish as pb
from tripwire import snapshot

SILVER = Path(__file__).resolve().parents[1] / "dbt" / "models" / "silver"


def test_public_payload_refuses_people_drafts_labels_and_the_config_name():
    ok = {"firms": [{"id": "acme-1a2b3c", "name": "Acme Harbor", "why_now": "Hiring 2 roles."}]}
    pb.check_public(ok, ["secret-config", "Is the team stretched yet, or fine?"])
    for bad_col in ("buyer_title", "opener", "label", "first_name", "email"):
        with pytest.raises(pb.PublishPrivacyError):
            pb.check_public({"firms": [{"id": "x", bad_col: "y"}]}, [])
    with pytest.raises(pb.PublishPrivacyError):  # the private config's name anywhere in a value
        pb.check_public({"runs": [{"run_id": "r", "mode": "secret-config"}]}, ["secret-config"])
    with pytest.raises(pb.PublishPrivacyError):  # a draft opener leaking into a public field
        pb.check_public({"firms": [{"id": "x", "why_now": "is the team stretched yet, or fine?"}]},
                        ["Is the team stretched yet, or fine?"])  # fmt: skip


def test_firm_ids_are_readable_stable_and_free_of_the_config():
    a = pb.firm_id("Acme Harbor REIT", "cik:0000000042")
    assert a == pb.firm_id("Acme Harbor REIT", "cik:0000000042")
    assert re.fullmatch(r"acme-harbor-reit-[0-9a-f]{6}", a)
    assert a != pb.firm_id("Acme Harbor REIT", "cik:0000000043")


def test_property_types_are_approximate_tags():
    assert pb.property_types(
        ["Larkspur Multifamily Fund II", "acquired a 300-unit apartment complex"]
    ) == ["multifamily"]
    assert set(pb.property_types(["Acme Logistics REIT", "self-storage portfolio"])) == {
        "industrial",
        "self_storage",
    }
    assert pb.property_types(["Acme Realty Trust"]) == []
    assert "data_centers" in pb.property_types(["Acme REIT"], "data_centers")


def test_snapshot_unpack_ignores_unsafe_paths(tmp_path, monkeypatch):
    monkeypatch.setattr(snapshot, "DATA_DIR", tmp_path)
    monkeypatch.setattr(snapshot, "DB_PATH", tmp_path / "tripwire.duckdb")
    path = tmp_path / "s.tar.gz"
    with tarfile.open(path, "w:gz") as tar:
        for name, data in (("tripwire.duckdb", b"db"), ("cache/llm/a.json", b"{}"), ("../evil.txt", b"x"),
                           ("cache/edgar/big.json", b"x"), ("other.txt", b"x")):  # fmt: skip
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    snapshot.unpack(path)
    assert (tmp_path / "tripwire.duckdb").read_bytes() == b"db"
    assert (tmp_path / "cache" / "llm" / "a.json").exists()
    assert not (tmp_path.parent / "evil.txt").exists() and not (tmp_path / "other.txt").exists()
    assert not (tmp_path / "cache" / "edgar").exists()  # only the small caches are restored


def test_a_failed_read_never_replaces_a_recent_good_one():
    con = duckdb.connect()
    con.execute(
        """create table hc (run_id varchar, config_name varchar, company_key varchar, company_name varchar,
           hiring_status varchar, layer varchar, source varchar, board_url varchar, careers_url varchar,
           reason varchar, detected varchar, n_postings integer, n_matching integer, note varchar,
           checked_at timestamp)"""
    )
    con.execute(
        """insert into hc values
           ('r1','c','a','A','checked',null,'workday',null,null,null,null,5,2,null,'2026-12-01'),
           ('r2','c','a','A','unchecked',null,null,null,null,'timed out',null,0,0,null,'2026-12-05'),
           ('r1','c','b','B','checked',null,'lever',null,null,null,null,3,1,null,'2026-11-01'),
           ('r2','c','b','B','unchecked',null,null,null,null,'blocked',null,0,0,null,'2026-12-05')"""
    )
    sql = (SILVER / "stg_hiring_checks.sql").read_text()
    sql = re.sub(r"\{\{\s*source\('bronze', 'raw_hiring_checks'\)\s*\}\}", "hc", sql)
    rows = {
        k: (st, src)
        for k, st, src in con.execute(
            f"select company_key, hiring_status, source from ({sql})"
        ).fetchall()
    }
    assert rows["a"] == ("checked", "workday")  # a timeout 4 days later doesn't wipe a good read
    assert rows["b"] == ("unchecked", None)  # a good read over 14 days older does age out
    assert len(rows) == 2


def test_new_supabase_keys_go_in_the_apikey_header_only():
    assert pb.auth_headers("sb_secret_abc") == {
        "apikey": "sb_secret_abc"
    }  # never as a Bearer token
    assert pb.auth_headers("sb_publishable_abc") == {"apikey": "sb_publishable_abc"}
    legacy = pb.auth_headers("eyJhbGciOiJIUzI1NiJ9.x.y")  # an old service_role JWT
    assert legacy["Authorization"] == "Bearer eyJhbGciOiJIUzI1NiJ9.x.y"
    with pytest.raises(RuntimeError, match="https"):
        pb.Supabase("http://example.supabase.co", "sb_secret_abc")


def test_the_secret_key_is_read_from_either_env_name(monkeypatch):
    from tripwire.settings import Settings

    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    monkeypatch.setenv("SUPABASE_SECRET_KEY", "sb_secret_test")
    s = Settings(_env_file=None)
    assert s.supabase_service_role_key.get_secret_value() == "sb_secret_test"
    assert "sb_secret_test" not in repr(s)  # a secret never prints


def test_supabase_url_may_be_the_project_or_the_api_url():
    assert pb.project_url("https://abc.supabase.co/rest/v1/") == "https://abc.supabase.co"
    assert pb.project_url("https://abc.supabase.co") == "https://abc.supabase.co"
    with pytest.raises(RuntimeError):
        pb.project_url("http://abc.supabase.co")


def test_the_site_never_links_to_linkedin():
    careers = "https://welltower.com/careers/"
    assert pb.public_link("https://www.linkedin.com/jobs/view/4488434540/", careers) == careers
    assert (
        pb.public_link("https://www.linkedin.com/jobs/view/1/", None) is None
    )  # left off the site
    assert pb.public_link("https://prologis.wd5.myworkdayjobs.com/job/1", careers).startswith(
        "https://prologis"
    )
    with pytest.raises(pb.PublishPrivacyError, match="linkedin"):
        pb.check_public({"signals": [{"source_url": "https://www.LinkedIn.com/jobs/view/1"}]}, [])


def test_every_publish_stamps_its_own_time_on_the_firms():
    p = pb.Payload("20261210T213523Z")
    assert p.published_at == "2026-12-10T21:35:23+00:00"
