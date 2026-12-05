from __future__ import annotations

from typing import Any

import httpx

READ_ONLY_TOOLS: tuple[str, ...] = (
    "search_patients", "open_chart", "view_encounters", "view_encounter_detail",
    "view_section", "view_results", "view_medications", "view_problem_list", "search_chart",
)


class EHRUnavailable(RuntimeError):
    """The simulator cannot be reached or logged into; the run must stop."""


class EHRToolError(RuntimeError):
    """A tool call (or auth) failed; the message is safe to show the model."""


class EHRClient:
    def __init__(self, base_url: str, *, username: str = "pairwise_attending",
                 password: str = "pairwise-local-only-password", http: httpx.Client | None = None):
        self.base_url = base_url.rstrip("/")
        self._http = http or httpx.Client(timeout=60.0)
        self._username = username
        self._password = password
        self._token: str | None = None

    def _request(self, method: str, path: str, **kw) -> httpx.Response:
        try:
            return self._http.request(method, self.base_url + path, **kw)
        except httpx.TransportError as e:
            raise EHRUnavailable(
                f"Cannot reach the EHR simulator at {self.base_url} ({type(e).__name__}). "
                "Start it with `docker compose up -d` in synthetic_hospital/."
            ) from e

    def _token_request(self) -> httpx.Response:
        return self._request("POST", "/auth/token", json={"username": self._username, "password": self._password})

    def login(self) -> None:
        r = self._token_request()
        if r.status_code == 401:
            reg = self._request("POST", "/auth/register", json={
                "username": self._username, "password": self._password, "role": "attending",
                "display_name": "Pairwise Agent", "department": "Internal Medicine",
            })
            if reg.status_code not in (201, 409):
                raise EHRUnavailable(
                    f"EHR simulator login failed: registering the agent user returned HTTP {reg.status_code} {reg.text[:200]}")
            r = self._token_request()
        if r.status_code != 200:
            raise EHRUnavailable(f"EHR simulator login failed: token request returned HTTP {r.status_code} {r.text[:200]}")
        try:
            token = r.json()["access_token"]
        except (ValueError, KeyError, TypeError) as e:
            raise EHRUnavailable(
                f"EHR simulator login failed: token reply has no access_token ({type(e).__name__}) {r.text[:200]}") from e
        if not isinstance(token, str) or not token:
            raise EHRUnavailable(f"EHR simulator login failed: token reply has an empty access_token {r.text[:200]}")
        self._token = token

    def tool_definitions(self) -> list[dict]:
        r = self._request("GET", "/agent/tools")
        if r.status_code != 200:
            raise EHRToolError(f"listing tools failed: HTTP {r.status_code}")
        by_name = {t["name"]: t for t in r.json()}
        missing = [n for n in READ_ONLY_TOOLS if n not in by_name]
        if missing:
            raise EHRToolError(f"simulator is missing tools: {', '.join(missing)}")
        return [by_name[n] for n in READ_ONLY_TOOLS]

    def call(self, name: str, arguments: dict) -> Any:
        if name not in READ_ONLY_TOOLS:
            raise EHRToolError(f"Tool {name!r} is not available.")
        if self._token is None:
            self.login()
        payload = {"tool_name": name, "arguments": arguments}
        r = self._request("POST", "/agent/tools", json=payload, headers={"Authorization": f"Bearer {self._token}"})
        if r.status_code == 401:
            self.login()
            r = self._request("POST", "/agent/tools", json=payload, headers={"Authorization": f"Bearer {self._token}"})
        if r.status_code != 200:
            try:
                detail = r.json().get("detail", r.text)
            except ValueError:
                detail = r.text
            raise EHRToolError(f"HTTP {r.status_code}: {str(detail)[:500]}")
        try:
            body = r.json()
        except ValueError as e:
            raise EHRToolError(f"The EHR returned invalid JSON: {r.text[:200]}") from e
        if not isinstance(body, dict):
            raise EHRToolError(f"The EHR returned an unexpected reply: {r.text[:200]}")
        return body.get("result")


def to_anthropic_tools(defs: list[dict]) -> list[dict]:
    return [{"name": d["name"], "description": d["description"], "input_schema": d["parameters"]} for d in defs]
