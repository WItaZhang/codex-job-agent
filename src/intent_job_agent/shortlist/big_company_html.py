"""Present the independent big-company feed with its own columns and browser marks."""

from pathlib import Path

from .ranking_html import Row, write_page

_DIRECTION = {"agent": "Agent", "risk": "风控", "recsys": "推荐", "other": "其他"}
_LEVEL = {"new_grad": "New grad", "early_career": "Early career", "mid": "Mid", "senior": "Senior"}
_COLUMNS = {
    "rank": "排名",
    "score": "分数",
    "direction": "方向",
    "level": "级别",
    "title": "岗位",
    "company": "公司",
    "location": "地点",
    "stamp": "首次看到",
    "reason": "理由",
}


def write(path: Path, day: str, listed: list[dict], meta: dict) -> None:
    rows = [
        Row(
            job=row["job"],
            ids=[row["job"].id],
            score=row["shown"],
            stamp=row["first_seen"],
            location=row["job"].location,
            direction="/".join(_DIRECTION.get(d, d) for d in row["direction"].split("/") if d),
            level=_LEVEL.get(row["level"], row["level"]),
            reason=row["reason"],
        )
        for row in listed
    ]
    summary = f"今日新增 {meta['new']} 个 · 粗筛排除 {meta['excluded']} 个 · 精排 {meta['judged']} 个"
    if meta["errors"]:
        summary += " · 来源异常 " + "；".join(f"{e['source']}（{e['error']}）" for e in meta["errors"])
    write_page(
        path,
        day,
        rows,
        title="大公司榜单",
        summary=summary,
        columns=_COLUMNS,
        storage_key="big-company-status-v1:",
        legacy_key="big-company-applied-v1:",
    )
