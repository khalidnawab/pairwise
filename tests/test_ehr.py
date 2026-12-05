import json

import httpx
import pytest

from pairwise.ehr import (READ_ONLY_TOOLS, EHRClient, EHRToolError, EHRUnavailable,
                          to_anthropic_tools)


class SimServer:
    """Minimal fake of the simulator's auth and tool endpoints."""

    def __init__(self, tool_defs, users=None):
        self.tool_defs = tool_defs
        self.users = dict(users or {})
        self.log = []
        self.expire_next = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content or b"{}")
        self.log.append((request.method, path))
        if path == "/auth/token":
            if self.users.get(body["username"]) != body["password"]:
                return httpx.Response(401, json={"detail": "Invalid username or password"})
            return httpx.Response(200, json={"access_token": "tok", "token_type": "bearer"})
        if path == "/auth/register":
            if body["username"] in self.users:
                return httpx.Response(409, json={"detail": "exists"})
            assert body["role"] == "attending"
            self.users[body["username"]] = body["password"]
            return httpx.Response(201, json={})
        if path == "/agent/tools" and request.method == "GET":
            return httpx.Response(200, json=self.tool_defs)
        if path == "/agent/tools":
            if self.expire_next:
                self.expire_next = False
                return httpx.Response(401, json={"detail": "expired"})
            assert request.headers["Authorization"] == "Bearer tok"
            if body["tool_name"] == "boom":
                return httpx.Response(500, text="Internal Server Error")
            return httpx.Response(200, json={"result": {"tool": body["tool_name"], "args": body["arguments"]}})
        return httpx.Response(404)


def client_for(server):
    return EHRClient("http://sim", http=httpx.Client(transport=httpx.MockTransport(server)))


def test_registers_on_first_login_then_calls(sim_fx):
    server = SimServer(sim_fx["tool_definitions"])
    ehr = client_for(server)
    assert ehr.call("open_chart", {"patient_id": 1}) == {"tool": "open_chart", "args": {"patient_id": 1}}
    assert ("POST", "/auth/register") in server.log


def test_existing_user_skips_register(sim_fx):
    server = SimServer(sim_fx["tool_definitions"], users={"pairwise_attending": "pairwise-local-only-password"})
    client_for(server).call("open_chart", {"patient_id": 1})
    assert ("POST", "/auth/register") not in server.log


def test_relogin_once_on_401(sim_fx):
    server = SimServer(sim_fx["tool_definitions"])
    ehr = client_for(server)
    ehr.call("open_chart", {"patient_id": 1})
    server.expire_next = True
    assert ehr.call("view_encounters", {"patient_id": 1})["tool"] == "view_encounters"


def test_write_tools_are_refused_without_a_request(sim_fx):
    server = SimServer(sim_fx["tool_definitions"])
    with pytest.raises(EHRToolError, match="not available"):
        client_for(server).call("submit_diagnosis", {})
    assert server.log == []


def test_server_error_becomes_tool_error(sim_fx, monkeypatch):
    server = SimServer(sim_fx["tool_definitions"])
    monkeypatch.setattr("pairwise.ehr.READ_ONLY_TOOLS", (*READ_ONLY_TOOLS, "boom"))
    with pytest.raises(EHRToolError, match="HTTP 500"):
        client_for(server).call("boom", {})


def test_unreachable_simulator():
    def down(request):
        raise httpx.ConnectError("refused")
    ehr = EHRClient("http://sim", http=httpx.Client(transport=httpx.MockTransport(down)))
    with pytest.raises(EHRUnavailable, match="docker compose up -d"):
        ehr.call("open_chart", {"patient_id": 1})


def test_tool_definitions_are_read_only_and_ordered(sim_fx):
    defs = client_for(SimServer(sim_fx["tool_definitions"])).tool_definitions()
    assert [d["name"] for d in defs] == list(READ_ONLY_TOOLS)


def test_to_anthropic_tools(sim_fx):
    tools = to_anthropic_tools(sim_fx["tool_definitions"][:1])
    assert set(tools[0]) == {"name", "description", "input_schema"}
    assert tools[0]["input_schema"]["type"] == "object"


def test_token_server_error_is_unavailable(sim_fx):
    def handler(request):
        if request.url.path == "/auth/token":
            return httpx.Response(500, text="boom")
        return httpx.Response(404)
    c = EHRClient("http://sim", http=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(EHRUnavailable) as e:
        c.login()
    assert "login failed" in str(e.value) and "500" in str(e.value)


def test_register_failure_is_unavailable():
    def handler(request):
        if request.url.path == "/auth/token":
            return httpx.Response(401, json={"detail": "no"})
        if request.url.path == "/auth/register":
            return httpx.Response(403, text="registration closed")
        return httpx.Response(404)
    c = EHRClient("http://sim", http=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(EHRUnavailable) as e:
        c.login()
    assert "login failed" in str(e.value) and "403" in str(e.value)


@pytest.mark.parametrize("body", [b"<html>proxy error</html>", b"[1, 2]", b'"just a string"'])
def test_non_json_200_tool_reply_is_tool_error(body):
    def handler(request):
        if request.url.path == "/auth/token":
            return httpx.Response(200, json={"access_token": "tok"})
        return httpx.Response(200, content=body)
    c = EHRClient("http://sim", http=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(EHRToolError, match="invalid JSON|unexpected"):
        c.call("open_chart", {"patient_id": 1})


@pytest.mark.parametrize("body", [b"not json", b'{"token": "x"}', b"[]", b'{"access_token": ""}'])
def test_bad_token_reply_is_unavailable(body):
    def handler(request):
        return httpx.Response(200, content=body)
    c = EHRClient("http://sim", http=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(EHRUnavailable, match="login failed"):
        c.login()
