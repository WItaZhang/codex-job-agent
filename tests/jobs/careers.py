"""Generate synthetic career-site search results and serve them offline."""

import json

import httpx

from intent_job_agent.jobs import career_sites


def google_job(n: int, title: str = "Machine Learning Engineer", countries=("US",)) -> list:
    job: list = [None] * 21
    job[0], job[1], job[7] = f"10{n}", title, "Waymo" if n == 9 else "Google"
    job[2] = f"https://www.google.com/about/careers/applications/signin?jobId=SYNTHETIC{n}"
    job[3] = [None, "<ul><li>SYNTHETIC responsibilities</li></ul>"]
    job[4] = [None, "<ul><li>SYNTHETIC qualifications</li></ul>"]
    job[10] = [None, "<p>SYNTHETIC about the job</p>"]
    job[19] = [None, "<p>SYNTHETIC minimum qualifications</p>"]
    job[9] = [[f"City {c}, {c}", [], f"City {c}", "00000", "ST", c] for c in countries]
    return job


def google_page(jobs: list, total: int) -> str:
    data = json.dumps([jobs, None, total, 20])
    return (
        "<html><script>AF_initDataCallback({key: 'ds:0', hash: '1', data:[[]], sideChannel: {}});</script>"
        f"<script>AF_initDataCallback({{key: 'ds:1', hash: '2', data:{data}, sideChannel: {{}}}});</script></html>"
    )


def microsoft_position(n: int, title: str = "Software Engineer II, AI") -> dict:
    return {
        "id": str(5000 + n),
        "displayJobId": str(200000 + n),
        "name": title,
        "locations": ["United States, Washington, Redmond"],
        "postedTs": 1795566960,
        "positionUrl": f"/careers/job/{5000 + n}",
    }


def hydration(data: dict) -> str:
    return f"<script>window.__staticRouterHydrationData = JSON.parse({json.dumps(json.dumps(data))});</script>"


class FakeSites:
    """Serves SYNTHETIC career-site pages. `results[provider][query]` is that search's full result list."""

    def __init__(self):
        self.results: dict[str, dict[str, list]] = {p: {} for p in career_sites.PROVIDERS}
        self.blocked: set[str] = set()
        self.broken_details: set[str] = set()
        self.requests: list[httpx.URL] = []

    def _slice(self, provider: str, query: str, start: int, size: int) -> tuple[list, int]:
        items = self.results[provider].get(query, [])
        return items[start : start + size], len(items)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request.url)
        url, params = request.url, request.url.params
        host = url.host
        provider = next(p for p, h in career_sites.HOSTS.items() if h == host)
        if provider in self.blocked:
            return httpx.Response(403, text="Access Denied")
        if provider == "google":
            page = int(params.get("page", "1"))
            assert params["location"] == "United States" and params["sort_by"] == "date"
            items, total = self._slice("google", params["q"], (page - 1) * 20, 20)
            return httpx.Response(200, text=google_page(items, total))
        if provider == "amazon":
            assert params["country"] == "USA" and params["sort"] == "recent"
            items, total = self._slice("amazon", params["base_query"], int(params["offset"]), 100)
            return httpx.Response(200, json={"hits": total, "jobs": items})
        if provider == "microsoft":
            if url.path.endswith("/position_details"):
                if params["position_id"] in self.broken_details:
                    return httpx.Response(500)
                return httpx.Response(200, json={"data": {"jobDescription": "<p>SYNTHETIC MS description</p>"}})
            assert params["sort_by"] == "timestamp"
            items, total = self._slice("microsoft", params["query"], int(params["start"]), 10)
            return httpx.Response(200, json={"data": {"positions": items, "count": total}})
        if provider == "apple":
            if url.path.startswith("/en-us/details/"):
                if url.path.split("/")[3] in self.broken_details:
                    return httpx.Response(500)
                jobs_data = {
                    "jobSummary": "SYNTHETIC summary",
                    "description": "SYNTHETIC Apple description",
                    "minimumQualifications": "SYNTHETIC minimum",
                    "preferredQualifications": "SYNTHETIC preferred",
                }
                return httpx.Response(200, text=hydration({"loaderData": {"jobDetails": {"jobsData": jobs_data}}}))
            assert params["location"] == "united-states-USA" and params["sort"] == "newest"
            page = int(params.get("page", "1"))
            items, total = self._slice("apple", params["search"], (page - 1) * 20, 20)
            search = {"searchResults": items, "totalRecords": total}
            return httpx.Response(200, text=hydration({"loaderData": {"search": search}}))
        if url.path.startswith("/jobs-guest/jobs/api/jobPosting/"):
            if url.path.rsplit("/", 1)[-1] in self.broken_details:
                return httpx.Response(500)
            return httpx.Response(200, text='<div class="show-more-less-html__markup"><p>SYNTHETIC LI</p></div>')
        assert params["f_C"] == "1337" and params["f_TPR"] == "r604800"
        items, _ = self._slice("linkedin", params["keywords"], int(params["start"]), 10)
        return httpx.Response(200, text="".join(items))

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handler))
