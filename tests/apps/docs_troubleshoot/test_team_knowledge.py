"""Exercise the cloud boundary against a disposable PostgreSQL database."""

import os

import pytest
from fastapi.testclient import TestClient

from react_agent.apps.docs_troubleshoot.cloud_database import CloudDatabase
from react_agent.server import cloud_workspace
from react_agent.server.fastapi_app import create_app


@pytest.fixture
def cloud(monkeypatch):
    dsn = os.environ.get("WORK_ASSISTANT_TEST_POSTGRES")
    if not dsn:
        pytest.skip("set WORK_ASSISTANT_TEST_POSTGRES to an isolated database")
    monkeypatch.setenv("REACT_AGENT_ALLOWED_HOSTS", "work.test")
    config = cloud_workspace.CloudSettings(
        CloudDatabase(dsn),
        "https://work.test",
        "https://idp.test",
        "test-client",
        "secret",
        "x" * 32,
    )
    app = create_app(initialize_runtime=False, cloud=config)
    with TestClient(app, base_url=config.origin) as admin:
        clients = [
            admin,
            TestClient(app, base_url=config.origin),
            TestClient(app, base_url=config.origin),
        ]
        assert admin.get("/v1/teams", headers={"X-Actor-Id": "forged"}).status_code == 401
        assert admin.get("/v1/tasks/private").status_code == 404
        for index, client in enumerate(clients):
            from uuid import uuid4

            subject = uuid4().hex
            token = cloud_workspace.start_session(
                config,
                {
                    "sub": subject,
                    "name": f"Employee {index}",
                    "email": subject + "@test.invalid",
                },
            )
            client.cookies.set(cloud_workspace.COOKIE, token)
            client.headers["Origin"] = config.origin
        yield (*clients, config)


def _new_doc(client, title):
    import base64
    from uuid import uuid4

    filename = uuid4().hex + ".txt"
    response = client.post(
        "/v1/docs/personal/ingest/folder-file",
        json={
            "filename": filename,
            "source_relative_path": "tests/" + filename,
            "content_base64": base64.b64encode(f"Markdown source for {title}".encode()).decode(),
            "title": title,
        },
    )
    assert response.status_code == 200, response.text
    doc = response.json()["document"]
    return client.get(f"/v1/docs/personal/documents/{doc['id']}").json()["document"]


def test_oidc_state_nonce_and_signed_login(cloud, monkeypatch):
    import base64
    import hashlib
    import time
    from urllib.parse import parse_qs, urlsplit
    from uuid import uuid4

    from authlib.integrations.httpx_client import AsyncOAuth2Client
    from authlib.integrations.httpx_client._compat import httpx2
    from joserfc import jwt
    from joserfc.jwk import RSAKey

    _, _, _, config = cloud
    key = RSAKey.generate_key(2048, parameters={"kid": "test-key"})
    authorization = {}
    issued_subject = uuid4().hex
    correct_nonce = True
    bad_signature = False

    async def fake_idp(_client, request, **kwargs):
        assert request.url.host == "idp.test"
        if request.url.path.endswith("openid-configuration"):
            payload = {
                "issuer": config.issuer,
                "authorization_endpoint": config.issuer + "/authorize",
                "token_endpoint": config.issuer + "/token",
                "jwks_uri": config.issuer + "/jwks",
                "id_token_signing_alg_values_supported": ["RS256"],
            }
        elif request.url.path == "/jwks":
            payload = {"keys": [key.as_dict(private=False)]}
        else:
            form = parse_qs(request.content.decode())
            verifier = form["code_verifier"][0]
            challenge = (
                base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
                .decode()
                .rstrip("=")
            )
            assert challenge == authorization["code_challenge"][0]
            now = int(time.time())
            signing_key = RSAKey.generate_key(2048) if bad_signature else key
            payload = {
                "access_token": "test-access",
                "token_type": "Bearer",
                "id_token": jwt.encode(
                    {"alg": "RS256", "kid": "test-key"},
                    {
                        "iss": config.issuer,
                        "aud": config.client_id,
                        "sub": issued_subject,
                        "iat": now,
                        "exp": now + 300,
                        "nonce": authorization["nonce"][0] if correct_nonce else "different",
                        "email": issued_subject + "@test.invalid",
                        "email_verified": True,
                    },
                    signing_key,
                ),
            }
        return httpx2.Response(200, json=payload, request=request)

    monkeypatch.setattr(AsyncOAuth2Client, "send", fake_idp)
    with TestClient(
        create_app(initialize_runtime=False, cloud=config), base_url=config.origin
    ) as browser:

        def start():
            response = browser.get("/auth/login", follow_redirects=False)
            assert response.status_code == 302
            authorization.update(parse_qs(urlsplit(response.headers["location"]).query))
            assert authorization["code_challenge_method"] == ["S256"]
            return authorization["state"][0]

        def finish(state):
            return browser.get(
                "/auth/callback", params={"state": state, "code": "issued"}, follow_redirects=False
            )

        assert finish("forged-state").status_code == 401
        correct_nonce = False
        assert finish(start()).status_code == 401
        correct_nonce = True
        bad_signature = True
        assert finish(start()).status_code == 401
        bad_signature = False
        response = finish(start())
        assert response.status_code == 303 and response.headers["location"] == "/ui"
        assert (
            "HttpOnly" in response.headers["set-cookie"]
            and "Secure" in response.headers["set-cookie"]
        )
        identity = browser.get("/v1/workspace").json()["user"]
        assert identity["email"] == issued_subject + "@test.invalid"
        assert browser.get("/v1/teams").status_code == 200


def _join(admin, member, path):
    invitation = admin.post(path + "/invitations", json={})
    assert invitation.status_code == 201, invitation.text
    response = member.post("/v1/teams/join", json={"code": invitation.json()["code"]})
    assert response.status_code == 200, response.text
    return invitation.json()


def _setup(cloud):
    admin, member, outsider, config = cloud
    person = member.get("/v1/workspace").json()["user"]
    team = admin.post("/v1/teams", json={"name": "Knowledge"}).json()["id"]
    path = "/v1/teams/" + team
    _join(admin, member, path)
    return admin, member, outsider, config, person, path


def test_single_use_invitations_identity_permissions_and_retry(cloud):
    import hashlib

    admin, member, outsider, config = cloud
    team = admin.post("/v1/teams", json={"name": "Invite team"}).json()
    path = "/v1/teams/" + team["id"]
    assert member.post(path + "/invitations", json={}).status_code == 404
    assert admin.post(path + "/members", json={"email": "ignored@test.invalid"}).status_code == 410
    created = admin.post(path + "/invitations", json={"can_publish": False}).json()
    assert len(created["code"]) == 43
    with config.database.connect() as connection:
        stored = connection.execute(
            "SELECT * FROM cloud_team_invitations WHERE id=%s", (created["id"],)
        ).fetchone()
        assert stored["code_hash"] == hashlib.sha256(created["code"].encode()).hexdigest()
        assert created["code"] not in str(stored)
    listing = admin.get(path + "/invitations").json()
    assert "code" not in listing["invitations"][0]
    assert "code_hash" not in listing["invitations"][0]
    assert admin.post("/v1/teams/join", json={"code": created["code"]}).json()["error"]["code"] == "already_member"
    # An already-present member does not consume the invitation. Restarting the app retains it.
    with TestClient(create_app(initialize_runtime=False, cloud=config), base_url=config.origin) as restarted:
        restarted.cookies.update(member.cookies)
        response = restarted.post("/v1/teams/join", json={"code": " " + created["code"] + " "},
                                  headers={"Origin": config.origin, "X-Actor-Id": "forged"})
        assert response.status_code == 200, response.text
        assert response.json() == {"id": team["id"], "name": team["name"], "role": "member", "can_publish": False}
    assert member.post(path + "/invitations", json={}).status_code == 403
    assert member.get(path + "/invitations").status_code == 403
    assert member.delete(path + "/invitations/" + created["id"]).status_code == 403
    assert outsider.post("/v1/teams/join", json={"code": created["code"]}).status_code == 409
    assert member.post("/v1/teams/join", json={"code": created["code"]}).status_code == 200
    person = member.get("/v1/workspace").json()["user"]
    assert admin.delete(path + "/members/" + person["id"]).status_code == 200
    assert member.post("/v1/teams/join", json={"code": created["code"]}).status_code == 409
    assert admin.get(path + "/invitations").json()["invitations"][0]["status"] == "used"


def test_invitation_expiry_revocation_collision_and_creator_role(cloud, monkeypatch):
    from react_agent.server import team_knowledge

    admin, member, outsider, config, person, path = _setup(cloud)
    created = admin.post(path + "/invitations", json={}).json()
    original_random = team_knowledge.secrets.token_urlsafe
    values = iter([created["code"], original_random(32)])
    monkeypatch.setattr(team_knowledge.secrets, "token_urlsafe", lambda _: next(values))
    another = admin.post(path + "/invitations", json={}).json()
    assert another["code"] != created["code"]
    monkeypatch.setattr(team_knowledge.secrets, "token_urlsafe", original_random)
    assert member.delete(path + "/invitations/" + created["id"]).status_code == 403
    assert admin.delete(path + "/invitations/" + created["id"]).status_code == 200
    assert outsider.post("/v1/teams/join", json={"code": created["code"]}).status_code == 409
    with config.database.connect() as connection:
        connection.execute("UPDATE cloud_team_invitations SET expires_at=now()-interval '1 second' WHERE id=%s",
                           (another["id"],))
    assert outsider.post("/v1/teams/join", json={"code": another["code"]}).status_code == 409
    # Pending invitations cannot be used after their creator loses administrator access.
    pending = admin.post(path + "/invitations", json={}).json()
    admin.patch(path + "/members/" + person["id"], json={"role": "admin"})
    admin_id = admin.get("/v1/workspace").json()["user"]["id"]
    member.patch(path + "/members/" + admin_id, json={"role": "member"})
    assert outsider.post("/v1/teams/join", json={"code": pending["code"]}).status_code == 409
    member.patch(path + "/members/" + admin_id, json={"role": "admin"})
    assert outsider.post("/v1/teams/join", json={"code": pending["code"]}).status_code == 409
    response = outsider.post("/v1/teams/join", json={"code": "invalid"}, headers={"Origin": "https://other.test"})
    assert response.status_code == 403
    outsider.cookies.clear()
    assert outsider.post("/v1/teams/join", json={"code": pending["code"]}).status_code == 401


def test_invitation_concurrent_redemption_and_transaction_rollback(cloud):
    import hashlib
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from uuid import uuid4

    admin, member, outsider, config = cloud
    team = admin.post("/v1/teams", json={"name": "Concurrent invite"}).json()["id"]
    path = "/v1/teams/" + team
    created = admin.post(path + "/invitations", json={}).json()
    barrier = Barrier(2)

    def join(client):
        barrier.wait(timeout=10)
        return client.post("/v1/teams/join", json={"code": created["code"]})

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(join, [member, outsider]))
    assert sorted(response.status_code for response in results) == [200, 409]
    assert len(admin.get(path + "/members").json()["members"]) == 2
    loser = member if results[0].status_code == 409 else outsider
    pending = admin.post(path + "/invitations", json={}).json()
    # Fail between membership insertion and invitation consumption: both must roll back.
    name = "test_invite_" + uuid4().hex
    digest = hashlib.sha256(pending["code"].encode()).hexdigest()
    with config.database.connect() as connection:
        connection.execute(f"""CREATE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN IF NEW.code_hash = '{digest}' THEN RAISE EXCEPTION 'test rollback'; END IF;
            RETURN NEW; END $$""")
        connection.execute(f"CREATE TRIGGER {name} BEFORE UPDATE ON cloud_team_invitations FOR EACH ROW EXECUTE FUNCTION {name}()")
    try:
        failed_client = TestClient(loser.app, base_url=config.origin, raise_server_exceptions=False)
        failed_client.cookies.update(loser.cookies)
        assert failed_client.post("/v1/teams/join", json={"code": pending["code"]},
                                  headers={"Origin": config.origin}).status_code == 500
        assert loser.get("/v1/teams").json()["teams"] == []
        with config.database.connect() as connection:
            assert connection.execute("SELECT used_at FROM cloud_team_invitations WHERE id=%s", (pending["id"],)).fetchone()["used_at"] is None
    finally:
        with config.database.connect() as connection:
            connection.execute(f"DROP TRIGGER {name} ON cloud_team_invitations")
            connection.execute(f"DROP FUNCTION {name}()")
    assert loser.post("/v1/teams/join", json={"code": pending["code"]}).status_code == 200


def _share(client, doc, teams):
    path = "/v1/docs/personal/documents/" + doc["id"] + "/visibility"
    previous = client.get(path).json()
    response = client.put(
        path,
        json={
            "base_revision": doc["revision"],
            "base_visibility_version": previous["visibility_version"],
            "team_ids": teams,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def _collection(admin, path, **overrides):
    response = admin.post(path + "/collections", json={"name": "This week", **overrides})
    assert response.status_code == 201, response.text
    return path + "/collections/" + response.json()["id"]


def _stream(client, path, **body):
    import json
    from uuid import uuid4

    response = client.post(
        path + "/chat/stream", json={"message": "Compare documents", "turn_id": uuid4().hex, **body}
    )
    assert response.status_code == 200, response.text
    frames = []
    for frame in response.text.split("\n\n"):
        lines = frame.splitlines()
        event = next((line[6:].strip() for line in lines if line.startswith("event:")), "")
        payload = "".join(line[5:].strip() for line in lines if line.startswith("data:"))
        if payload:
            frames.append((event, json.loads(payload)))
    return frames


def _install_model(monkeypatch, callback=None):
    import json
    from react_agent import llm

    class Model:
        provider_name = "ollama"
        model = "isolated-analysis"
        api_key = ""

        def chat(self, messages, *, tool_defs, **kwargs):
            tool_messages = [message for message in messages if message.get("role") == "tool"]
            # The real ReAct runtime executes the registered read-only tools.
            names = {entry["function"]["name"] for entry in tool_defs}
            assert not names or names == {"collection_search", "collection_read"}
            if not tool_messages:
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "list",
                            "type": "function",
                            "function": {"name": "collection_search", "arguments": "{}"},
                        }
                    ],
                }
            listed = next(
                (message for message in tool_messages if message.get("tool_call_id") == "list"),
                None,
            )
            data = json.loads(listed["content"]) if listed else {}
            if len(tool_messages) == 1 and data.get("documents"):
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "read",
                            "type": "function",
                            "function": {
                                "name": "collection_read",
                                "arguments": json.dumps(
                                    {"document_id": data["documents"][0]["id"]}
                                ),
                            },
                        }
                    ],
                }
            if callback:
                callback(messages)
            answer = "FINAL ANSWER: Evidence-based comparison."
            if kwargs.get("on_delta"):
                kwargs["on_delta"](answer)
            return {"role": "assistant", "content": answer}

    monkeypatch.setattr(llm, "build_session_llm", lambda **kwargs: Model())


def test_live_documents_audiences_and_role_boundaries(cloud):
    admin, member, outsider, _, person, path = _setup(cloud)
    team = path.split("/")[-1]
    private = _new_doc(member, "Private source")
    collection = _collection(
        admin, path, tags=["Data"], audience="selected", audience_ids=[person["id"]]
    )
    assert admin.get(path + "/sources").json()["total"] == 0
    assert member.get(collection + "/documents").json()["total"] == 0
    assert member.post(path + "/collections", json={"name": "forged"}).status_code == 403
    assert outsider.get(collection + "/documents").status_code == 404
    _share(member, private, [team])
    assert admin.get(path + "/sources").json()["total"] == 1
    assert member.get(collection + "/documents").json()["total"] == 0
    response = member.patch(
        "/v1/docs/personal/documents/" + private["id"],
        json={"tags": ["Data"], "body": "Current shared body", "base_revision": 1},
    )
    assert response.status_code == 200, response.text
    rows = member.get(collection + "/documents").json()
    assert rows["total"] == 1
    item = rows["documents"][0]
    assert item["revision"] == 2
    assert (
        member.get(collection + "/documents/" + item["id"]).json()["body"] == "Current shared body"
    )
    assert admin.get("/v1/docs/personal/documents/" + private["id"]).status_code == 404
    # Second ordinary member cannot access a selected-audience collection or the retired broad route.
    _join(admin, outsider, path)
    assert outsider.get(path + "/collections").json()["collections"] == []
    assert outsider.get(collection + "/statistics").status_code == 404
    assert outsider.get(collection + "/documents/" + item["id"]).status_code == 404
    assert outsider.get(path + "/documents").status_code == 410
    assert outsider.get(path + "/sources").status_code == 403
    assert member.get(collection + "/statistics").json()["documents"] == 1
    assert member.put(collection + "/documents/" + item["id"] + "/favorite").status_code == 200
    assert member.get(collection + "/favorites").json()["document_ids"] == [item["id"]]
    assert outsider.get(collection + "/favorites").status_code == 404
    _share(member, {**private, "revision": 2}, [])
    assert member.get(collection + "/documents").json()["total"] == 0
    assert member.get(collection + "/documents/" + item["id"]).status_code == 404
    assert member.get(collection + "/statistics").json()["documents"] == 0
    assert member.get(collection + "/favorites").json()["document_ids"] == []


def test_sharing_versions_last_admin_and_member_removal(cloud):
    admin, member, _, _, person, path = _setup(cloud)
    admin_id = admin.get("/v1/workspace").json()["user"]["id"]
    team = path.split("/")[-1]
    target = path + "/members/" + person["id"]
    doc = _new_doc(member, "Consent")
    visibility = "/v1/docs/personal/documents/" + doc["id"] + "/visibility"
    assert admin.patch(path + "/members/" + admin_id, json={"role": "member"}).status_code == 409
    assert admin.delete(path + "/members/" + admin_id).status_code == 409
    assert member.patch(target, json={"role": "admin"}).status_code == 403
    admin.patch(target, json={"can_publish": False})
    assert (
        member.put(
            visibility, json={"base_revision": 1, "base_visibility_version": 0, "team_ids": [team]}
        ).status_code
        == 403
    )
    admin.patch(target, json={"can_publish": True})
    _share(member, doc, [team])
    collection = _collection(admin, path)
    assert (
        member.put(
            visibility, json={"base_revision": 1, "base_visibility_version": 0, "team_ids": []}
        ).status_code
        == 409
    )
    assert admin.delete(target).status_code == 200
    assert member.get(collection + "/documents").status_code == 404
    assert admin.get(collection + "/documents").json()["total"] == 0
    _join(admin, member, path)
    assert (
        member.get(collection + "/documents").json()["total"] == 0
    )  # rejoin does not restore consent


def test_pages_date_basis_and_filter_before_pagination(cloud):
    from psycopg.types.json import Jsonb
    from uuid import uuid4

    admin, member, _, config, person, path = _setup(cloud)
    team = path.split("/")[-1]
    with config.database.connect() as connection:
        for index in range(205):
            document = uuid4().hex
            saved = "2026-11-01T00:00:00Z" if index == 0 else "2026-11-27T00:00:00Z"
            data = {
                "id": document,
                "title": "Old match" if index == 0 else "Recent",
                "body": "Notes",
                "summary": "",
                "tags": ["Data" if index == 0 else "Other"],
                "ingested_at": saved,
                "updated_at": "2026-11-28T00:00:00Z",
            }
            import json

            connection.execute(
                "INSERT INTO personal_documents VALUES(%s,%s,1,%s,%s)",
                (person["id"], document, index, json.dumps(data)),
            )
            connection.execute(
                "INSERT INTO personal_document_revisions VALUES(%s,%s,1,NULL,%s,%s)",
                (person["id"], document, json.dumps(data), saved),
            )
            connection.execute(
                "INSERT INTO knowledge_shares VALUES(%s,%s,%s,%s,%s)",
                (uuid4().hex, person["id"], document, team, uuid4().hex),
            )
    all_docs = _collection(admin, path)
    result = member.get(all_docs + "/documents", params={"offset": 200}).json()
    assert (
        result["total"] == 205 and len(result["documents"]) == 5 and result["next_offset"] is None
    )
    collection = _collection(
        admin,
        path,
        tags=["Data", "Missing"],
        since="2026-11-01",
        until="2026-11-01",
        member_ids=[person["id"]],
    )
    assert member.get(collection + "/documents").json()["total"] == 1
    updated = _collection(admin, path, date_basis="updated", since="2026-11-28", until="2026-11-28")
    assert member.get(updated + "/documents").json()["total"] == 205
    assert member.get(all_docs + "/documents", params={"limit": 0}).status_code == 422


def test_agent_runtime_sessions_retries_stale_and_revocation(cloud, monkeypatch):
    admin, member, outsider, config, _, path = _setup(cloud)
    team = path.split("/")[-1]
    doc = _new_doc(member, "Evidence")
    _share(member, doc, [team])
    collection = _collection(admin, path)
    _install_model(monkeypatch)
    frames = _stream(member, collection, turn_id="stable-turn")
    results = [data["result"] for event, data in frames if event == "result"]
    assert len(results) == 1, frames
    result = results[0]
    session = result["session_id"]
    assert result["coverage"]["read"] == 1 and result["sources"][0]["revision"] == 1
    assert any(event == "tool_call" for event, _ in frames)
    assert not any("observation" in data for _, data in frames)
    history = member.get(collection + "/sessions/" + session).json()
    assert history["turns"][0]["answer"] == "Evidence-based comparison."
    assert admin.get(collection + "/sessions/" + session).status_code == 404
    assert outsider.get(collection + "/sessions/" + session).status_code == 404
    replay = _stream(member, collection, turn_id="stable-turn", session_id=session)
    assert next(data["result"] for event, data in replay if event == "result")["replayed"]
    private = "/v1/docs/personal/documents/" + doc["id"]
    member.patch(private, json={"body": "New evidence", "base_revision": 1})
    assert member.get(collection + "/sessions/" + session).json()["turns"][0]["stale"]
    # New app instance restores the same private analysis history.
    with TestClient(
        create_app(initialize_runtime=False, cloud=config), base_url=config.origin
    ) as restarted:
        restarted.cookies.update(member.cookies)
        assert restarted.get(collection + "/sessions/" + session).json()["turns"][0]["stale"]
    _share(member, {**doc, "revision": 2}, [])
    hidden = member.get(collection + "/sessions/" + session).json()["turns"][0]
    assert (
        hidden["hidden"]
        and "answer" not in hidden
        and "question" not in hidden
        and "sources" not in hidden
    )
    _share(member, {**doc, "revision": 2}, [team])
    assert member.get(collection + "/sessions/" + session).json()["turns"][0]["hidden"]
    fresh = _stream(member, collection, session_id=session)
    assert any(event == "result" for event, _ in fresh), fresh
    restored = member.get(collection + "/sessions/" + session).json()["turns"]
    assert restored[0]["hidden"] and not restored[-1]["hidden"]


def test_revocation_during_model_call_drops_answer_and_out_of_scope_tools(cloud, monkeypatch):
    admin, member, _, _, _, path = _setup(cloud)
    team = path.split("/")[-1]
    doc = _new_doc(member, "Scoped")
    _share(member, doc, [team])
    collection = _collection(admin, path)

    def revoke(_messages):
        _share(member, doc, [])

    _install_model(monkeypatch, revoke)
    frames = _stream(member, collection)
    assert not any(event in {"result", "answer_delta", "answer"} for event, _ in frames), frames
    assert any(event == "scope_changed" for event, _ in frames)


def test_collection_changes_hide_old_analysis_and_do_not_leak_in_history(cloud, monkeypatch):
    admin, member, _, _, _, path = _setup(cloud)
    doc = _new_doc(member, "Scoped")
    _share(member, doc, [path.split("/")[-1]])
    collection = _collection(admin, path)
    _install_model(monkeypatch)
    result = next(
        data["result"] for event, data in _stream(member, collection) if event == "result"
    )
    config = admin.get(path + "/collections").json()["collections"][0]
    assert (
        admin.put(collection, json={**config, "base_revision": 1, "tags": ["Other"]}).status_code
        == 200
    )
    assert member.get(collection + "/sessions/" + result["session_id"]).json()["turns"][0]["hidden"]
    assert member.get(collection + "/documents").json()["total"] == 0


def test_legacy_snapshot_conversion_never_grants_automatically(cloud):
    from psycopg.types.json import Jsonb
    from uuid import uuid4

    admin, member, _, config, person, path = _setup(cloud)
    team = path.split("/")[-1]
    publication = uuid4().hex
    with config.database.connect() as connection:
        connection.execute(
            "INSERT INTO cloud_publications(id,team_id,owner_id,revision,snapshot) VALUES(%s,%s,%s,1,%s)",
            (
                publication,
                team,
                person["id"],
                Jsonb(
                    {
                        "title": "Legacy",
                        "body": "Historical text",
                        "summary": "",
                        "tags": ["Archive"],
                        "url": "",
                    }
                ),
            ),
        )
    collection = _collection(admin, path)
    assert member.get(collection + "/documents").json()["total"] == 0
    assert (
        admin.post(
            path + "/legacy/" + publication + "/convert", json={"base_revision": 1}
        ).status_code
        == 404
    )
    response = member.post(path + "/legacy/" + publication + "/convert", json={"base_revision": 1})
    assert response.status_code == 200, response.text
    assert (
        member.get("/v1/docs/personal/documents/" + response.json()["document_id"]).json()[
            "document"
        ]["body"]
        == "Historical text"
    )
    assert member.get(collection + "/documents").json()["total"] == 1
    assert member.get("/v1/docs/personal/legacy-shares").json()["documents"] == []


def test_change_notifications_reconnect_and_membership_revocation(cloud):
    import asyncio
    from starlette.requests import Request
    from react_agent.apps.docs_troubleshoot.cloud_database import workspace_scope
    from react_agent.server.team_collections import changes

    admin, member, _, config, person, path = _setup(cloud)
    team = path.split("/")[-1]
    doc = _new_doc(member, "Notifications")
    _share(member, doc, [team])

    async def receive():
        await asyncio.sleep(60)
        return {"type": "http.request", "body": b""}

    request = Request(
        {"type": "http", "method": "GET", "path": path + "/changes", "headers": []}, receive=receive
    )
    request.state.cloud_user = person

    async def observe():
        with workspace_scope(config.database):
            response = await changes(team, request)
        iterator = response.body_iterator
        first = await iterator.__anext__()
        member.patch(
            "/v1/docs/personal/documents/" + doc["id"], json={"body": "Changed", "base_revision": 1}
        )
        second = await iterator.__anext__()
        assert "event: changed" in first and "event: changed" in second and first != second
        assert "Notifications" not in first and "Changed" not in second
        admin.delete(path + "/members/" + person["id"])
        revoked = await iterator.__anext__()
        assert "event: scope_revoked" in revoked
        await iterator.aclose()

    asyncio.run(observe())


def test_source_leaves_then_reenters_collection_without_resurrecting_history(cloud, monkeypatch):
    admin, member, _, _, _, path = _setup(cloud)
    doc = _new_doc(member, "Tag source")
    private = "/v1/docs/personal/documents/" + doc["id"]
    member.patch(private, json={"tags": ["Data"], "base_revision": 1})
    doc["revision"] = 2
    _share(member, doc, [path.split("/")[-1]])
    collection = _collection(admin, path, tags=["Data"])
    _install_model(monkeypatch)
    result = next(
        data["result"] for event, data in _stream(member, collection) if event == "result"
    )
    # No history request occurs while the source is out of scope.
    member.patch(private, json={"tags": ["Other"], "base_revision": 2})
    member.patch(private, json={"tags": ["Data"], "base_revision": 3})
    assert member.get(collection + "/sessions/" + result["session_id"]).json()["turns"][0]["hidden"]


def test_session_concurrency_model_failure_and_scope_tool_denial(cloud, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from react_agent import llm
    from react_agent.server import team_agent

    admin, member, _, _, _, path = _setup(cloud)
    first = _new_doc(member, "In range")
    second = _new_doc(member, "Out of range")
    team = path.split("/")[-1]
    for doc in (first, second):
        _share(member, doc, [team])
    member.patch(
        "/v1/docs/personal/documents/" + first["id"], json={"tags": ["Allowed"], "base_revision": 1}
    )
    collection = _collection(admin, path, tags=["Allowed"])

    def inspect(_messages):
        # A valid share outside this collection must still be denied to tools.
        source = admin.get(path + "/sources").json()["documents"]
        other = next(doc["id"] for doc in source if doc["document_id"] == second["id"])
        with pytest.raises(team_agent.TeamError):
            team_agent.collection_read(other)

    _install_model(monkeypatch, inspect)
    initial = next(
        data["result"] for event, data in _stream(member, collection) if event == "result"
    )
    entered = threading.Event()
    release = threading.Event()

    def block(_messages):
        entered.set()
        assert release.wait(10)

    _install_model(monkeypatch, block)
    with ThreadPoolExecutor(1) as pool:
        task = pool.submit(_stream, member, collection, session_id=initial["session_id"])
        try:
            assert entered.wait(10)
            duplicate = _stream(member, collection, session_id=initial["session_id"])
            assert any(
                event == "error" and data["error"]["code"] == "session_busy"
                for event, data in duplicate
            ), duplicate
        finally:
            release.set()
        assert any(event == "result" for event, _ in task.result())

    def unavailable(**kwargs):
        raise ValueError("No model")

    monkeypatch.setattr(llm, "build_session_llm", unavailable)
    failed = _stream(member, collection, session_id=initial["session_id"])
    assert any(
        event == "error" and data["error"]["code"] == "model_unavailable" for event, data in failed
    )
    assert not any(event == "result" for event, _ in failed)


def test_partial_read_coverage_and_client_cancel_do_not_commit_success(cloud, monkeypatch):
    from react_agent.server import streaming

    admin, member, _, _, _, path = _setup(cloud)
    doc = _new_doc(member, "Long source")
    member.patch(
        "/v1/docs/personal/documents/" + doc["id"],
        json={"body": "长文内容" * 4000, "base_revision": 1},
    )
    doc["revision"] = 2
    _share(member, doc, [path.split("/")[-1]])
    collection = _collection(admin, path)
    _install_model(monkeypatch)
    result = next(
        data["result"] for event, data in _stream(member, collection) if event == "result"
    )
    assert result["coverage"]["read"] == 1 and result["coverage"]["fully_read"] == 0
    source = result["sources"][0]
    assert source["ranges"] == [[0, 6000]] and source["total_chars"] == 16000

    def cancel(_messages):
        streaming.request_cancel()

    _install_model(monkeypatch, cancel)
    cancelled = _stream(member, collection, session_id=result["session_id"])
    assert not any(event == "result" for event, _ in cancelled)
    turns = member.get(collection + "/sessions/" + result["session_id"]).json()["turns"]
    assert len(turns) == 1
