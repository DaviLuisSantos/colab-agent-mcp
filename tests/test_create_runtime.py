import json

import pytest

from colab_agent_mcp.cli_side import create_runtime as api


class Response:
    def __init__(self, body, status=200):
        self.status_code, self.text = status, json.dumps(body)

    def json(self):
        return json.loads(self.text)


class Google:
    """A fake Colab API. `answers` are the replies to creation and polling, in order."""
    def __init__(self, *answers, eligible=True):
        self.answers, self.calls, self.eligible = list(answers), [], eligible

    def request(self, method, url, headers, timeout, params=None, json=None):
        path = url.removeprefix(api.BASE)
        self.calls.append((method, path, params, json))
        assert headers["X-Goog-User-Project"] == "my-project"
        if path.endswith("runtimespecs"):
            return Response({"runtimeSpecs": [{"eligible": self.eligible, "key": {
                "accelerator": "L4", "variant": "VARIANT_GPU", "shape": "SHAPE_STANDARD"}}]})
        if method == "DELETE":
            return Response({})
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    @property
    def methods(self):
        return [c[0] for c in self.calls]


PENDING = Response({"name": "operations/1"})
READY = Response({"name": "operations/1", "done": True, "response": {"connectionInfo": {"url": "https://vm"}}})


@pytest.fixture(autouse=True)
def _environment(monkeypatch):
    monkeypatch.setenv("COLAB_MCP_PROJECT", "my-project")
    monkeypatch.setattr(api.time, "sleep", lambda _: None)


def test_polls_the_operation_and_registers_the_vm():
    google, registered = Google(PENDING, PENDING, OSError("dropped"), READY), []
    api.create(google, registered.append, "L4", True)
    assert registered == ["https://vm"]
    assert google.methods.count("POST") == 1 and "DELETE" not in google.methods
    assert google.calls[1][3]["runtimeSpec"]["shape"] == "SHAPE_STANDARD"  # L4 has no high-memory shape
    assert google.calls[2][1] == "/v1beta/operations/1:wait"


def test_no_capacity_reports_the_reason_and_cleans_up():
    google = Google(Response({"done": True, "error": {"code": 9, "message": "x", "details": [{"reason": "NO_RUNTIMES"}]}}))
    with pytest.raises(api.Refused) as e:
        api.create(google, None, "L4", False)
    assert e.value.reason == "NO_RUNTIMES" and google.methods == ["GET", "POST", "DELETE"]


def test_vm_that_cannot_be_registered_is_deleted():
    def fail(_):
        raise api.Refused("NOT_LISTED", "")
    google = Google(READY)
    with pytest.raises(api.Refused):
        api.create(google, fail, "L4", False)
    assert google.methods[-1] == "DELETE" and google.calls[1][2]["runtimeId"] in google.calls[-1][1]


def test_gpu_not_available_to_the_account_is_not_requested():
    google = Google(eligible=False)
    with pytest.raises(api.Refused, match="does not list"):
        api.create(google, None, "L4", False)
    assert google.methods == ["GET"]


def test_project_without_the_api():
    google = Google(Response({"error": {"code": 403, "message": "m", "details": [{"reason": "SERVICE_DISABLED"}]}}, 403))
    with pytest.raises(api.Refused) as e:
        api.create(google, None, "L4", False)
    assert e.value.rc == 5 and e.value.reason == "SERVICE_DISABLED"
