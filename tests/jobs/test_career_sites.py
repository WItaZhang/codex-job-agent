"""Big-company official career sites.

Every response here is SYNTHETIC and served offline via httpx.MockTransport; only the response shapes follow what the
public endpoints returned on 2026-11-24.
"""

import httpx
import pytest
import yaml
from pydantic import ValidationError

from intent_job_agent.jobs import career_sites
from intent_job_agent.jobs.boards import BoardSpec
from intent_job_agent.jobs.discovery import DiscoveryError
from intent_job_agent.store import Store
from intent_job_agent.tools import Toolbox
from intent_job_agent.tools.apply import applicants
from tests.jobs.careers import FakeSites, google_job, microsoft_position
from tests.support import BASE_INTENT, BASE_VOCAB, settings

# Synthetic payloads in each site's shape


def amazon_job(n: int, title: str = "Applied Scientist") -> dict:
    return {
        "id_icims": str(1000 + n),
        "id": f"uuid-{n}",
        "title": title,
        "company_name": "Annapurna Labs (U.S.) Inc." if n == 9 else "Amazon.com Services LLC",
        "normalized_location": "Seattle, Washington, USA",
        "location": "US, WA, Seattle",
        "job_path": f"/en/jobs/{1000 + n}/synthetic-role",
        "posted_date": "November 24, 2026",
        "description": "SYNTHETIC description<br/>more",
        "basic_qualifications": "- SYNTHETIC basic",
        "preferred_qualifications": "- SYNTHETIC preferred",
    }


def apple_result(n: int, title: str = "ML Engineer") -> dict:
    return {
        "positionId": str(200600000 + n),
        "postingTitle": title,
        "transformedPostingTitle": "ml-engineer",
        "locations": [{"name": "Cupertino", "countryName": "United States of America"}],
        "postDateInGMT": "2026-11-24T01:18:08Z",
        "jobSummary": "SYNTHETIC summary",
        "team": {"teamName": "Machine Learning and AI"},
    }


def linkedin_card(n: int, title: str = "Senior Software Engineer, AI") -> str:
    job_id = 4400000000 + n
    return (
        f'<li><div class="base-card" data-entity-urn="urn:li:jobPosting:{job_id}">'
        f'<a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/synthetic-{job_id}?trk=x"></a>'
        f'<h3 class="base-search-card__title">{title}</h3><h4 class="base-search-card__subtitle">LinkedIn</h4>'
        '<span class="job-search-card__location">Sunnyvale, CA</span><time datetime="2026-11-20"></time></div></li>'
    )


@pytest.fixture
def fake():
    return FakeSites()


@pytest.fixture
def slept(monkeypatch):
    waits: list[float] = []
    monkeypatch.setattr(career_sites.time, "sleep", waits.append)
    return waits


def listing(fake, provider, queries=("machine learning",), max_pages=5, delay=0.0):
    return career_sites.list_site(
        provider,
        list(queries),
        company=provider.title(),
        timeout_seconds=5,
        request_delay_seconds=delay,
        max_pages=max_pages,
        client=fake.client(),
    )


# Parsing


def test_google_parses_the_embedded_results_and_keeps_only_us_postings(fake, slept):
    fake.results["google"]["machine learning"] = [
        google_job(1),
        google_job(2, countries=("CA",)),
        google_job(3, countries=("CA", "US")),
        google_job(9),
    ]
    jobs = {j.title + j.url[-3:]: j for j in listing(fake, "google")}
    assert len(jobs) == 3
    first = listing(fake, "google")[0]
    assert (first.source, first.board, first.company) == ("google", "google", "Google")
    assert first.url == "https://www.google.com/about/careers/applications/jobs/results/101"
    assert "SYNTHETIC responsibilities" in first.description and "SYNTHETIC minimum" in first.description
    assert first.location == "City US, US"
    waymo = next(j for j in listing(fake, "google") if j.url.endswith("/109"))
    assert waymo.company == "Google" and waymo.attributes["employer"] == "Waymo"


def test_amazon_parses_the_full_text_from_the_list(fake, slept):
    fake.results["amazon"]["machine learning"] = [amazon_job(1), amazon_job(9)]
    one, nine = listing(fake, "amazon")
    assert (one.title, one.company, one.location) == ("Applied Scientist", "Amazon", "Seattle, Washington, USA")
    assert one.url == "https://www.amazon.jobs/en/jobs/1001/synthetic-role"
    assert "SYNTHETIC description" in one.description and "SYNTHETIC preferred" in one.description
    assert nine.attributes["employer"] == "Annapurna Labs (U.S.) Inc."


def test_microsoft_lists_then_reads_details(fake, slept):
    fake.results["microsoft"]["machine learning"] = [microsoft_position(1)]
    (job,) = listing(fake, "microsoft")
    assert job.url == "https://apply.careers.microsoft.com/careers/job/5001"
    assert job.location == "United States, Washington, Redmond" and job.description == ""
    full = career_sites.read_detail(job, timeout_seconds=5, client=fake.client())
    assert full.description == "SYNTHETIC MS description"


def test_apple_parses_the_hydration_data_then_reads_details(fake, slept):
    fake.results["apple"]["machine learning"] = [apple_result(1)]
    (job,) = listing(fake, "apple")
    assert job.url == "https://jobs.apple.com/en-us/details/200600001/ml-engineer"
    assert job.location == "Cupertino, United States of America"
    full = career_sites.read_detail(job, timeout_seconds=5, client=fake.client())
    assert "SYNTHETIC Apple description" in full.description and "SYNTHETIC minimum" in full.description


def test_linkedin_parses_guest_cards_then_reads_details(fake, slept):
    fake.results["linkedin"]["machine learning"] = [linkedin_card(1)]
    (job,) = listing(fake, "linkedin")
    assert job.url == "https://www.linkedin.com/jobs/view/4400000001"
    assert (job.title, job.location, job.company) == ("Senior Software Engineer, AI", "Sunnyvale, CA", "Linkedin")
    full = career_sites.read_detail(job, timeout_seconds=5, client=fake.client())
    assert full.description == "SYNTHETIC LI"


# Searching


def test_a_posting_found_by_two_queries_is_one_job(fake, slept):
    fake.results["amazon"]["machine learning"] = [amazon_job(1), amazon_job(2)]
    fake.results["amazon"]["applied scientist"] = [amazon_job(2), amazon_job(3)]
    jobs = listing(fake, "amazon", queries=("machine learning", "applied scientist"))
    assert sorted(j.url for j in jobs) == [
        f"https://www.amazon.jobs/en/jobs/{1000 + n}/synthetic-role" for n in (1, 2, 3)
    ]


@pytest.mark.parametrize(
    ("provider", "make", "size"),
    [("google", google_job, 20), ("amazon", amazon_job, 100), ("microsoft", microsoft_position, 10),
     ("apple", apple_result, 20), ("linkedin", linkedin_card, 10)],
)  # fmt: skip
def test_paging_stops_at_the_end_and_at_max_pages(fake, slept, provider, make, size):
    fake.results[provider]["machine learning"] = [make(n) for n in range(size + 1)]
    assert len(listing(fake, provider)) == size + 1
    assert len(fake.requests) == 2  # stops at the total, or (linkedin, which reports none) at a short page
    fake.requests.clear()
    fake.results[provider]["machine learning"] = [make(n) for n in range(size * 4)]
    assert len(listing(fake, provider, max_pages=2)) == size * 2
    assert len(fake.requests) == 2


def test_requests_are_spaced_and_linkedin_waits_at_least_six_seconds(fake, slept):
    fake.results["amazon"]["machine learning"] = [amazon_job(n) for n in range(150)]
    listing(fake, "amazon", delay=1.5)
    assert slept == [1.5]
    slept.clear()
    fake.results["linkedin"]["machine learning"] = [linkedin_card(n) for n in range(15)]
    listing(fake, "linkedin", delay=1.5)
    assert slept and all(wait >= 6 for wait in slept)
    slept.clear()
    fake.results["microsoft"]["machine learning"] = [microsoft_position(n) for n in range(15)]
    listing(fake, "microsoft", delay=1.5)  # rate-limited the first real run at two seconds (2026-11-24)
    assert slept and all(wait >= 6 for wait in slept)


@pytest.mark.parametrize("provider", career_sites.PROVIDERS)
def test_a_blocked_site_is_an_error_not_an_empty_list(fake, slept, provider):
    fake.blocked.add(provider)
    with pytest.raises(DiscoveryError):
        listing(fake, provider)


def test_a_page_without_its_data_is_an_error(slept):
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text="<html>nothing</html>")))
    for provider in ("google", "apple"):
        with pytest.raises(DiscoveryError):
            career_sites.list_site(
                provider, ["ml"], company="X", timeout_seconds=5, request_delay_seconds=0, max_pages=1, client=client
            )


# Configuration


def test_career_sites_need_queries_and_only_they_take_them():
    BoardSpec(provider="google", board="google", company="Google", queries=("machine learning",))
    with pytest.raises(ValidationError):
        BoardSpec(provider="google", board="google", company="Google")
    with pytest.raises(ValidationError):
        BoardSpec(provider="greenhouse", board="acme", queries=("ml",))
    with pytest.raises(ValidationError):
        BoardSpec(provider="amazon", board="google", queries=("ml",))  # the board names the site itself


# Through the tools


@pytest.fixture
def box(tmp_path, fake):
    data = tmp_path / "data"
    data.mkdir()
    s = settings()
    box = Toolbox(s, Store(tmp_path / "agent.sqlite", s), data_dir=data, http_client=fake.client())
    (data / "intent.yaml").write_text(
        yaml.safe_dump({"intent": BASE_INTENT, "vocabulary": BASE_VOCAB}, allow_unicode=True), encoding="utf-8"
    )
    box.initialize_intent(str(data / "intent.yaml"))
    boards = [
        {"provider": p, "board": p, "company": p.title(), "queries": ["machine learning"]}
        for p in ("google", "microsoft", "linkedin")
    ]
    (data / "boards.yaml").write_text(yaml.safe_dump({"boards": boards}), encoding="utf-8")
    return box


def reports(box):
    return {b["provider"]: b for b in box.fetch_boards(wait=True)["boards"]}


def test_one_blocked_site_does_not_stop_the_others(box, fake, slept):
    fake.results["google"]["machine learning"] = [google_job(1)]
    fake.results["microsoft"]["machine learning"] = [microsoft_position(1)]
    fake.blocked.add("linkedin")
    result = reports(box)
    assert result["google"]["new"] == 1 and result["microsoft"]["new"] == 1
    assert result["linkedin"]["error"]
    rows = box.store.db.execute("SELECT board FROM board_snapshots").fetchall()
    assert sorted(r["board"] for r in rows) == ["google", "microsoft"]


def test_details_are_read_only_for_new_postings_and_a_failed_one_waits(box, fake, slept):
    fake.results["microsoft"]["machine learning"] = [microsoft_position(1), microsoft_position(2)]
    fake.broken_details.add("5002")
    assert reports(box)["microsoft"]["new"] == 1
    (stored,) = [j for j in box.store.jobs() if j.source == "microsoft"]
    assert stored.description == "SYNTHETIC MS description"
    fake.broken_details.clear()
    fake.requests.clear()
    assert reports(box)["microsoft"]["new"] == 1  # the one that failed, read now
    details = [u for u in fake.requests if u.path.endswith("/position_details")]
    assert [u.params["position_id"] for u in details] == ["5002"]


def test_a_posting_missing_from_the_next_search_is_not_closed(box, fake, slept):
    fake.results["google"]["machine learning"] = [google_job(1)]
    reports(box)
    fake.results["google"]["machine learning"] = []
    reports(box)
    (job,) = [j for j in box.store.jobs() if j.source == "google"]
    assert box.store.is_open(job)


def test_site_params_go_into_every_list_request_without_overriding_the_adapter(fake, slept):
    fake.results["apple"]["machine learning"] = [apple_result(n) for n in range(25)]
    career_sites.list_site(
        "apple",
        ["machine learning"],
        company="Apple",
        timeout_seconds=5,
        request_delay_seconds=0,
        max_pages=5,
        client=fake.client(),
        site_params={"team": "machine-learning-and-ai-SFTWR-MCHLN", "sort": "relevance"},
    )
    assert len(fake.requests) == 2
    assert all(u.params["team"] == "machine-learning-and-ai-SFTWR-MCHLN" for u in fake.requests)
    assert all(u.params["sort"] == "newest" for u in fake.requests)
    BoardSpec(provider="apple", board="apple", queries=("ml",), site_params={"team": "x"})
    with pytest.raises(ValidationError):
        BoardSpec(provider="greenhouse", board="acme", site_params={"team": "x"})


def test_a_linkedin_page_with_content_but_no_cards_is_an_error(slept):
    """A login wall or a changed page is not an empty result (review 3); an empty body is."""
    wall = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text="<html>Sign in</html>")))
    with pytest.raises(DiscoveryError):
        career_sites.list_site(
            "linkedin", ["ml"], company="LinkedIn", timeout_seconds=5, request_delay_seconds=0, max_pages=1, client=wall
        )
    empty = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text="  ")))
    assert (
        career_sites.list_site(
            "linkedin",
            ["ml"],
            company="LinkedIn",
            timeout_seconds=5,
            request_delay_seconds=0,
            max_pages=1,
            client=empty,
        )
        == []
    )


@pytest.mark.parametrize("path", [".evil.example/x", "", "x/y"])
def test_a_posting_link_must_stay_on_the_site(fake, slept, path):
    """A path that changes the host, or no path at all, makes the posting invalid (review 4)."""
    bad = amazon_job(1)
    bad["job_path"] = path
    fake.results["amazon"]["machine learning"] = [bad]
    with pytest.raises(DiscoveryError):
        listing(fake, "amazon")
    bad_ms = microsoft_position(1)
    bad_ms["positionUrl"] = path
    fake.results["microsoft"]["machine learning"] = [bad_ms]
    with pytest.raises(DiscoveryError):
        listing(fake, "microsoft")


def test_career_sites_are_company_sites_with_a_named_employer(box, fake, slept):
    """Official-site postings are not treated as a placeholder employer or a job-board listing (review 5)."""
    from intent_job_agent.jobs import duplicates

    fake.results["google"]["machine learning"] = [google_job(1)]
    reports(box)
    (job,) = [j for j in box.store.jobs() if j.source == "google"]
    assert "" not in applicants.company_names(box, job.id)
    assert duplicates.apply_key(job) is not None
    assert set(career_sites.PROVIDERS) <= duplicates.COMPANY_SITES


def test_linkedin_past_the_last_page_is_an_empty_result(slept):
    """What the live endpoint answered past the end on 2026-11-24: a doctype and an empty comment, no text."""
    end = httpx.Client(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, text="<!DOCTYPE html>\n\n<!---->  "))
    )
    found = career_sites.list_site(
        "linkedin", ["ml"], company="LinkedIn", timeout_seconds=5, request_delay_seconds=0, max_pages=1, client=end
    )
    assert found == []
