"""The user's list of company boards (data/local/boards.yaml) and the source-scope filters.

`title_include` and `country_include` narrow which postings are worth tagging at all. They are source
settings, not part of the intent model, and are never changed by calibration.
"""

import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator, model_validator

from ..domain import InvariantError, Job
from . import avature, career_sites


class BoardSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    provider: Literal[
        "greenhouse", "lever", "ashby", "smartrecruiters", "workable", "avature",
        "google", "amazon", "microsoft", "apple", "linkedin",
    ]  # fmt: skip
    board: str  # a board token; for avature, the site's HTTPS address; for a career site, its own name
    company: str = ""
    title_include: tuple[str, ...] = ()
    country_include: tuple[str, ...] = ()  # avature only: whole comma-separated parts of the location
    queries: tuple[str, ...] = ()  # career sites only: what to search for
    site_params: dict[str, str] = {}  # career sites only: extra list-request parameters, e.g. Apple's team

    @field_validator("board")
    @classmethod
    def _site_address(cls, board: str, info) -> str:
        return avature.site_url(board) if info.data.get("provider") == "avature" else board

    @model_validator(mode="after")
    def _country_filter_only_on_avature(self) -> "BoardSpec":
        if self.country_include and self.provider != "avature":
            raise ValueError("country_include is only available for avature boards")
        if self.provider in career_sites.PROVIDERS:
            if self.board != self.provider:
                raise ValueError(f"a {self.provider} career site's board is {self.provider!r}")
            if not self.queries or not all(q.strip() for q in self.queries):
                raise ValueError("a career site needs nonempty queries")
        elif self.queries or self.site_params:
            raise ValueError("queries and site_params are only available for career sites")
        return self

    def keeps(self, job: Job) -> bool:
        # Word-start match: "engineer" keeps Engineering, "AI" no longer keeps Retail.
        if self.title_include and not any(
            re.search(r"(?<![^\W_])" + re.escape(word.strip()), job.title, re.IGNORECASE) for word in self.title_include
        ):
            return False
        if not self.country_include or not job.location.strip():
            return True  # an unknown location is kept rather than lost
        parts = {part.strip().casefold() for part in job.location.split(",")}
        return any(country.strip().casefold() in parts for country in self.country_include)


def load_boards(path: Path) -> list[BoardSpec]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return [BoardSpec.model_validate(item) for item in data.get("boards", [])]
    except (OSError, yaml.YAMLError, ValidationError, AttributeError) as error:
        raise InvariantError(f"Invalid boards file {path}: {error}") from error
