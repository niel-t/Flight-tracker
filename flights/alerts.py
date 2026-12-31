"""Price drop detection, ntfy phone notifications and GitHub issues (which GitHub emails to you)."""
import logging

import httpx

log = logging.getLogger("alerts")


def detect_drop(prev: float | None, new: float | None, target: float | None, threshold_pct: float,
                target_only: bool = False) -> str | None:
    """Why the new cheapest price is worth an alert, or None. target_only: stay quiet above the target."""
    if new is None:
        return None
    if target and new <= target and (prev is None or prev > target):
        return "below target"
    if target_only and not (target and new <= target):
        return None
    if prev and new <= prev * (1 - threshold_pct / 100):
        return f"dropped {round((1 - new / prev) * 100)}%"
    return None


def send_ntfy(topic: str, title: str, message: str, url: str = "", server: str = "https://ntfy.sh") -> bool:
    if not topic:
        return False
    headers = {"Title": title.encode("utf-8").decode("latin-1", "ignore"), "Tags": "airplane"}
    if url:
        headers["Click"] = url
    try:
        r = httpx.post(f"{server.rstrip('/')}/{topic}", content=message.encode("utf-8"), headers=headers, timeout=20)
        return r.status_code < 300
    except httpx.HTTPError as e:
        log.warning("ntfy failed: %s", e)
        return False


def open_issue(repo: str, token: str, title: str, message: str) -> bool:
    """Opens an issue that mentions and is assigned to the repository's owner, so GitHub notifies them."""
    if not (repo and token):
        return False
    owner = repo.split("/")[0]
    try:
        r = httpx.post(f"https://api.github.com/repos/{repo}/issues", timeout=20,
                       headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
                       json={"title": title, "body": f"@{owner} {message}", "assignees": [owner]})
        if r.status_code != 201:
            log.warning("GitHub issue failed: HTTP %s", r.status_code)
        return r.status_code == 201
    except httpx.HTTPError as e:
        log.warning("GitHub issue failed: %s", e)
        return False
