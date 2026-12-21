"""Publish a verified tree and reconcile its branch and pull request."""

from urllib.parse import quote, urlsplit

import httpx2

from incident_agent.publication import (
    COMMIT_SHA,
    GITHUB_API,
    REPOSITORY_NAME,
    github_token,
)


def publish_pull_request(github, *, key, base_sha, tree_sha, files, issue, report, repair_summary=None,
                         source_sha=None):
    repository = github.get("repository") if isinstance(github, dict) else None
    if (not isinstance(repository, str) or not REPOSITORY_NAME.fullmatch(repository)
            or repository.casefold() == "hexlet-components/incident-lab"
            or any(part in {".", ".."} for part in repository.split("/"))):
        return {"error": "GITHUB_TARGET_DENIED"}
    if not all(isinstance(sha, str) and COMMIT_SHA.fullmatch(sha) for sha in (base_sha, tree_sha)):
        return {"error": "INVALID_COMMIT"}
    if not isinstance(source_sha, str) or not COMMIT_SHA.fullmatch(source_sha):
        source_sha = None
    if not isinstance(issue, dict) or type(issue.get("issueNumber")) is not int:
        return {"error": "ISSUE_REQUIRED"}
    api = github.get("apiBase", GITHUB_API)
    try:
        parsed = urlsplit(api)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.query or parsed.fragment:
            return {"error": "INVALID_GITHUB_API_BASE"}
    except (TypeError, ValueError):
        return {"error": "INVALID_GITHUB_API_BASE"}
    headers = {"Accept": "application/vnd.github+json"}
    if "apiBase" not in github:
        token = github_token()
        if not token:
            return {"error": "GITHUB_TOKEN_REQUIRED"}
        headers["Authorization"] = f"Bearer {token}"
    branch = f"incident/{key}"
    owner = repository.split("/")[0]
    endpoint = f"{api.rstrip('/')}/repos/{repository}"
    hypotheses = report.get("hypotheses") or []
    facts = report.get("facts") or []
    explanation = "\n".join(str(item.get("claim", "")) for item in [*facts, *hypotheses]
                            if isinstance(item, dict) and item.get("claim"))
    behavior = repair_summary or "Изменение исправляет исследованный сценарий и добавляет регрессионный тест."
    body = (f"Closes #{issue['issueNumber']}\n\n## Причина\n{explanation or report.get('action', 'Сбой приложения')}\n\n"
            f"## Изменение поведения\n{behavior}\n\n"
            f"## Проверки\nТест воспроизводит дефект на {base_sha}; тесты, линтер и независимый сценарий прошли.\n"
            f"Проверенное дерево: {tree_sha}\n\n## Риски\nИзменение может затронуть соседние сценарии.\n\n"
            "## Границы проверки\nПроверены регрессионный тест, набор тестов и независимый сценарий на чистых данных.\n\n"
            "## Как отменить изменение\nОтмените коммит с помощью git revert. Изменения данных потребуют отдельного восстановления.")

    def request(client, method, path, **kwargs):
        response = client.request(method, endpoint + path, **kwargs)
        response.raise_for_status()
        return response.json()

    def lookup_pr(client):
        items = request(client, "GET", "/pulls", params={"state": "open", "head": f"{owner}:{branch}",
                                                          "base": github.get("base", "main")})
        return next((item for item in items if isinstance(item, dict)), None)

    try:
        with httpx2.Client(headers=headers, timeout=15, follow_redirects=False) as client:
            encoded = quote(branch, safe="/")
            ref_response = client.get(endpoint + f"/git/ref/heads/{encoded}")
            if ref_response.status_code == 404:
                parent = base_sha
                existing_branch = False
            else:
                ref_response.raise_for_status()
                parent = ref_response.json()["object"]["sha"]
                existing_branch = True
            try:
                parent_commit = request(client, "GET", f"/git/commits/{parent}")
            except httpx2.HTTPStatusError as error:
                if existing_branch or source_sha is None or error.response.status_code != 404:
                    raise
                parent = source_sha
                parent_commit = request(client, "GET", f"/git/commits/{parent}")
            if not existing_branch:
                parent = parent_commit.get("sha", parent)
            parent_tree = parent_commit["tree"]["sha"]
            if parent_tree == tree_sha:
                commit_sha = parent
            else:
                entries = [{"path": path, "mode": "100644", "type": "blob", "content": content}
                           if content is not None else {"path": path, "mode": "100644", "type": "blob", "sha": None}
                           for path, content in files.items()]
                # Build on the original tree so an updated branch has exactly the verified tree.
                try:
                    base_tree = request(client, "GET", f"/git/commits/{base_sha}")["tree"]["sha"]
                except httpx2.HTTPStatusError as error:
                    if source_sha is None or error.response.status_code != 404:
                        raise
                    base_tree = request(client, "GET", f"/git/commits/{source_sha}")["tree"]["sha"]
                remote_tree = request(client, "POST", "/git/trees", json={"base_tree": base_tree, "tree": entries})["sha"]
                if remote_tree != tree_sha:
                    return {"error": "TREE_MISMATCH"}
                commit_sha = request(client, "POST", "/git/commits", json={"message": f"fix: resolve incident {key}",
                                     "tree": remote_tree, "parents": [parent]})["sha"]
                if existing_branch:
                    request(client, "PATCH", f"/git/refs/heads/{encoded}", json={"sha": commit_sha, "force": False})
                else:
                    try:
                        request(client, "POST", "/git/refs", json={"ref": f"refs/heads/{branch}", "sha": commit_sha})
                    except httpx2.HTTPError:
                        observed = request(client, "GET", f"/git/ref/heads/{encoded}")
                        if observed["object"]["sha"] != commit_sha:
                            raise
            pr = lookup_pr(client)
            if pr is None:
                try:
                    pr = request(client, "POST", "/pulls", json={"title": report.get("title", "Fix incident"),
                                 "body": body, "head": branch, "base": github.get("base", "main")})
                except httpx2.HTTPError:
                    pr = lookup_pr(client)
                    if pr is None:
                        raise
            elif pr.get("body") != body:
                pr = request(client, "PATCH", f"/pulls/{pr['number']}", json={"body": body})
            return {"issueNumber": issue["issueNumber"], "issueUrl": issue.get("issueUrl"),
                    "prNumber": pr["number"], "prUrl": pr["html_url"], "branch": branch,
                    "commitSha": commit_sha, "treeSha": tree_sha}
    except (httpx2.HTTPError, ValueError, KeyError, TypeError):
        return {"error": "GITHUB_PUBLICATION_FAILED"}
