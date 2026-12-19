"""Real model, real files: the generated corpus through the engine, the CLI and the server."""
import http.client
import json
import socket
import threading
import time

import pytest
from make_samples import generate

from twinsift import cli, engine, scan, server


@pytest.fixture(scope="module")
def corpus(tmp_path_factory):
    root = tmp_path_factory.mktemp("corpus") / "files"
    manifest = generate(root, seed=5, image_families=9, doc_families=6, others=2)
    return root, manifest


def test_pipeline_finds_replicas_without_network(corpus, tmp_path, monkeypatch):
    root, manifest = corpus

    def no_network(*args, **kwargs):
        raise AssertionError("the pipeline tried to use the network")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    analysis = engine.run([str(root)], data_dir=tmp_path)
    family = {f["path"]: f["family"] for f in manifest["files"]}
    together = [{family.get(m.file.rel.replace("\\", "/")) for m in g.members} for g in analysis.groups]
    mixed = [t for t in together if len(t) > 1 and not all(n.startswith("burst") for n in t)]
    assert not mixed
    for group in analysis.groups:  # a suggestion always has an identical file that stays
        kept = {m.file.sha for m in group.members if not m.suggested}
        assert all(m.file.sha in kept for m in group.members if m.suggested)
    again = engine.run([str(root)], data_dir=tmp_path)
    assert again.result.cache_hits > 0 and len(again.groups) == len(analysis.groups)


def test_cli_is_a_dry_run_by_default(corpus, tmp_path, monkeypatch, capsys):
    root, _ = corpus
    monkeypatch.setattr(scan, "DATA_DIR", tmp_path)
    before = sorted(p for p in root.rglob("*"))
    assert cli.main(["clean", str(root), "--html", str(tmp_path / "r.html")]) == 0
    assert "Dry run" in capsys.readouterr().out
    assert sorted(p for p in root.rglob("*")) == before
    assert "Twinsift report" in (tmp_path / "r.html").read_text(encoding="utf-8")


@pytest.fixture
def live(tmp_path):
    app = server.App(tmp_path)
    httpd = server.make_server(0, app)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]

    def call(method, path, body=None, **headers):
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        headers = {"X-Twinsift-Token": app.token, "Content-Type": "application/json", **headers}
        headers = {k: v for k, v in headers.items() if v is not None}
        connection.request(method, path, body=json.dumps(body) if body is not None else None,
                           headers=headers)
        response = connection.getresponse()
        return response.status, response.read()

    yield app, call
    httpd.shutdown()
    httpd.server_close()


def test_server_rejects_foreign_requests(live):
    _, call = live
    assert call("GET", "/api/status")[0] == 200
    assert call("GET", "/api/status", **{"X-Twinsift-Token": None})[0] == 403
    assert call("GET", "/", Host="evil.example")[0] == 403
    assert call("POST", "/api/undo", {}, Origin="http://evil.example")[0] == 403
    assert call("POST", "/api/undo", {}, **{"X-Twinsift-Token": "guess"})[0] == 403
    assert call("POST", "/api/undo", {}, **{"Content-Type": "text/plain"})[0] == 403
    assert call("GET", "/thumb?id=1&token=guess", **{"X-Twinsift-Token": None})[0] == 403
    assert call("GET", "/..%2fserver.py")[0] == 404
    assert call("POST", "/api/scan", {"folders": ["C:\\"]})[0] == 400


def test_server_scan_compare_quarantine_undo(live, corpus):
    app, call = live
    root, _ = corpus
    assert call("POST", "/api/scan", {"folders": [str(root)]})[0] == 200
    for _ in range(600):
        if not app.status["running"]:
            break
        time.sleep(0.2)
    status, body = call("GET", "/api/results")
    data = json.loads(body)
    assert status == 200 and data["groups"]
    image = next(g for g in data["groups"] if g["kind"] == "image")
    status, jpeg = call("GET", f"/thumb?id={image['members'][0]['id']}&token={app.token}")
    assert status == 200 and jpeg[:2] == b"\xff\xd8"
    doc = next(g for g in data["groups"] if g["kind"] == "document")
    a, b = doc["members"][0]["id"], doc["members"][1]["id"]
    assert call("GET", f"/api/diff?a={a}&b={b}")[0] == 200
    ids = [m["id"] for g in data["groups"] for m in g["members"] if m["suggested"]]
    status, body = call("POST", "/api/quarantine", {"ids": ids})
    journal = json.loads(body)
    assert status == 200 and len(journal["entries"]) == len(ids) and not journal["skipped"]
    status, body = call("POST", "/api/undo", {"batch": journal["id"]})
    assert len(json.loads(body)["restored"]) == len(ids)
