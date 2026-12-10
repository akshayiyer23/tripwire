"""A board read through a site scan is saved, and a saved board is read without the homepage
(sites that block cloud IPs answer CI with HTTP 403)."""

from tripwire.hiring import HiringWaterfall
from tripwire.models import Company, Posting
from tripwire.sources.careers import CareersScan


class Finder:
    def __init__(self, scan: CareersScan) -> None:
        self.scan_result, self.calls = scan, 0

    def scan(self, domain: str) -> CareersScan:
        self.calls += 1
        return self.scan_result


class Reader:
    def __init__(self, ok: set[str]) -> None:
        self.ok = ok

    def read(self, platform: str, ident: str):
        if f"{platform}|{ident}" in self.ok:
            return [
                Posting("Analyst, Acquisitions", "https://x/job/1", "https://x/feed")
            ], "https://x/feed"
        return None, "failed"


def firm(**kw) -> Company:
    return Company(name="Hines", source="seed", domain="hines.com", **kw)


def test_a_board_found_by_a_site_scan_is_returned_for_saving():
    scan = CareersScan(
        homepage_status=200,
        careers_url="https://hines.com/careers",
        detected=[("icims", "careers-hines")],
    )
    r = HiringWaterfall(Finder(scan), Reader({"icims|careers-hines"}), llm=None).check(firm())
    assert r.status == "checked" and r.ats_board == "icims|careers-hines"


def test_a_saved_board_is_read_even_when_the_homepage_blocks_us():
    finder = Finder(CareersScan(homepage_status=403))
    r = HiringWaterfall(finder, Reader({"icims|careers-hines"}), llm=None).check(
        firm(ats_board="icims|careers-hines")
    )
    assert r.status == "checked" and r.source == "icims" and finder.calls == 0


def test_a_saved_board_that_stopped_working_falls_back_to_the_site():
    finder = Finder(CareersScan(homepage_status=403))
    r = HiringWaterfall(finder, Reader(set()), llm=None).check(
        firm(ats_board="icims|careers-hines")
    )
    assert r.status == "unchecked" and r.reason == "homepage_http_403" and finder.calls == 1
