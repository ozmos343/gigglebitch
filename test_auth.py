"""community identity (step 1) — pytest suite.

run:  .venv/bin/python -m pytest test_auth.py -v
uses a throwaway GIGGLE_DATA_DIR (set before importing server, so the
real data-local db is never touched) and a real webauthn ceremony:
a fake authenticator builds fmt=none attestations and ES256
assertions with a generated P-256 key, and the api verifies them
through the real py_webauthn path — no mocked verification anywhere
in the passkey tests. oauth callbacks are exercised with the provider
exchange mocked (no provider credentials exist on any box yet), which
tests the state / link / merge / exchange-code machinery around it.
"""

import base64
import hashlib
import io
import json
import os
import sqlite3
import tempfile
import uuid

import cbor2

os.environ["GIGGLE_DATA_DIR"] = tempfile.mkdtemp(prefix="gb-auth-test-")
os.environ.pop("GIGGLE_API_TOKEN", None)
for var in ("DISCORD_CLIENT_ID", "DISCORD_CLIENT_SECRET", "GITHUB_CLIENT_ID",
            "GITHUB_CLIENT_SECRET", "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET"):
    os.environ.pop(var, None)

import pytest  # noqa: E402
from cryptography.hazmat.primitives import hashes  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

import auth as auth_mod  # noqa: E402
import server as server_mod  # noqa: E402
import store as store_mod  # noqa: E402

RP = "casuconsulto.click"
ORIGIN = "https://glitch.casuconsulto.click"


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _png_bytes() -> bytes:
    img = Image.new("RGB", (8, 8), (10, 20, 30))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _handle(prefix="user"):
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


class FakeAuthenticator:
    """a webauthn authenticator: holds one P-256 key and one
    credential id, answers registration and authentication ceremonies
    with real fmt=none attestation / ES256 assertion bytes."""

    def __init__(self):
        self.priv = ec.generate_private_key(ec.SECP256R1())
        nums = self.priv.public_key().public_numbers()
        self.x = nums.x.to_bytes(32, "big")
        self.y = nums.y.to_bytes(32, "big")
        self.cred_id = os.urandom(16)

    def _auth_data(self, flags, count=0, attested=False):
        data = hashlib.sha256(RP.encode()).digest() + bytes([flags]) + count.to_bytes(4, "big")
        if attested:
            cose = cbor2.dumps({1: 2, 3: -7, -1: 1, -2: self.x, -3: self.y})
            data += b"\x00" * 16 + len(self.cred_id).to_bytes(2, "big") + self.cred_id + cose
        return data

    def registration_credential(self, challenge: str) -> dict:
        auth_data = self._auth_data(0x45, attested=True)
        attestation = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth_data})
        client_data = json.dumps(
            {"type": "webauthn.create", "challenge": challenge,
             "origin": ORIGIN, "crossOrigin": False}).encode()
        return {"id": b64u(self.cred_id), "rawId": b64u(self.cred_id),
                "type": "public-key", "transports": ["internal"],
                "response": {"clientDataJSON": b64u(client_data),
                             "attestationObject": b64u(attestation)}}

    def authentication_credential(self, challenge: str, account_id: str, count=1) -> dict:
        auth_data = self._auth_data(0x05, count=count)
        client_data = json.dumps(
            {"type": "webauthn.get", "challenge": challenge,
             "origin": ORIGIN, "crossOrigin": False}).encode()
        signature = self.priv.sign(
            auth_data + hashlib.sha256(client_data).digest(), ec.ECDSA(hashes.SHA256()))
        return {"id": b64u(self.cred_id), "rawId": b64u(self.cred_id),
                "type": "public-key",
                "response": {"clientDataJSON": b64u(client_data),
                             "authenticatorData": b64u(auth_data),
                             "signature": b64u(signature),
                             "userHandle": b64u(account_id.encode())}}


@pytest.fixture(scope="module")
def client():
    return TestClient(server_mod.app)


def register(client, handle, token=None):
    """a full passkey registration; returns (authenticator, account, session_token)."""
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    r = client.post("/auth/passkey/register/begin", json={"handle": handle}, headers=headers)
    assert r.status_code == 200, r.text
    authnr = FakeAuthenticator()
    cred = authnr.registration_credential(r.json()["challenge"])
    r = client.post("/auth/passkey/register/finish", json={"credential": cred})
    assert r.status_code == 200, r.text
    body = r.json()
    return authnr, body["account"], body["session_token"]


def login(client, authnr, handle, account_id):
    r = client.post("/auth/passkey/login/begin", json={"handle": handle})
    assert r.status_code == 200, r.text
    cred = authnr.authentication_credential(r.json()["challenge"], account_id)
    r = client.post("/auth/passkey/login/finish", json={"credential": cred})
    assert r.status_code == 200, r.text
    return r.json()["session_token"]


def me(client, token):
    return client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})


# ---------- passkeys: real ceremonies ----------

def test_passkey_register_login_round_trip(client):
    handle = _handle("roundtrip")
    authnr, account, token = register(client, handle)
    assert account["handle"] == handle
    assert account["id"].startswith("acc-")
    assert token
    r = me(client, token)
    assert r.status_code == 200, r.text
    assert r.json()["account"]["handle"] == handle
    assert len(r.json()["passkeys"]) == 1
    assert r.json()["providers"] == []
    token2 = login(client, authnr, handle, account["id"])
    assert token2 != token
    assert me(client, token2).status_code == 200
    # the second passkey attaches to the same account when authed
    _, _, _ = register(client, _handle("second"), token=token2)
    r = me(client, token2)
    assert len(r.json()["passkeys"]) == 2


def test_passkey_register_validation(client):
    handle = _handle("taken")
    register(client, handle)
    # taken handle (case-insensitive)
    r = client.post("/auth/passkey/register/begin", json={"handle": handle.upper()})
    assert r.status_code == 409, r.text
    for bad in ("ab", "UPPER CASE", "has space", "a" * 33, "with-dash", ""):
        r = client.post("/auth/passkey/register/begin", json={"handle": bad})
        assert r.status_code == 400, (bad, r.text)


def test_passkey_login_errors(client):
    handle = _handle("loginerr")
    authnr, account, _ = register(client, handle)
    # unknown handle
    r = client.post("/auth/passkey/login/begin", json={"handle": _handle("nobody")})
    assert r.status_code == 404
    # a credential answering a different challenge fails verification
    r = client.post("/auth/passkey/login/begin", json={"handle": handle})
    assert r.status_code == 200
    cred = authnr.authentication_credential("AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
                                            account["id"])
    r = client.post("/auth/passkey/login/finish", json={"credential": cred})
    assert r.status_code == 400, r.text
    # a replayed registration challenge is gone after use
    r = client.post("/auth/passkey/register/finish",
                    json={"credential": authnr.registration_credential("x")})
    assert r.status_code == 400


# ---------- sessions ----------

def test_session_require_revoke_expire(client):
    _, _, token = register(client, _handle("sess"))
    assert me(client, None).status_code in (401, 422)  # no header at all
    r = client.get("/auth/me", headers={"Authorization": "Bearer nonsense"})
    assert r.status_code == 401
    r = client.post("/auth/logout", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert me(client, token).status_code == 401
    # expiry: a session whose expires_at is past is a 401 (re-login)
    _, account, token2 = register(client, _handle("exp"))
    conn = sqlite3.connect(str(store_mod.DB_PATH))
    conn.execute("UPDATE sessions SET expires_at='2000-01-01T00:00:00+00:00' "
                 "WHERE account_id=?", (account["id"],))
    conn.commit()
    conn.close()
    assert me(client, token2).status_code == 401


# ---------- handles ----------

def test_handle_change_and_uniqueness(client):
    h1, h2 = _handle("alpha"), _handle("beta")
    _, _, token = register(client, h1)
    register(client, h2)
    new = _handle("renamed")
    r = client.post("/auth/handle", json={"handle": new},
                    headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200, r.text
    assert r.json()["account"]["handle"] == new
    assert me(client, token).json()["account"]["handle"] == new
    # taken (case-insensitive) and malformed both refused
    r = client.post("/auth/handle", json={"handle": h2.upper()},
                    headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 409
    r = client.post("/auth/handle", json={"handle": "no spaces"},
                    headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 400


# ---------- providers: unconfigured ----------

def test_providers_unconfigured(client):
    r = client.get("/auth/providers")
    assert r.status_code == 200
    assert r.json() == {"providers": [
        {"provider": "discord", "configured": False},
        {"provider": "github", "configured": False},
        {"provider": "google", "configured": False},
    ]}
    for provider in ("discord", "github", "google"):
        r = client.get(f"/auth/{provider}/login", follow_redirects=False)
        assert r.status_code == 503, (provider, r.text)
        assert "not configured" in r.text


# ---------- link / unlink ----------

def test_unlink_last_way_in_refuses(client):
    # a provider-only account cannot unlink its only way in
    account = store_mod.create_account(_handle("onlydiscord"))
    store_mod.link_provider(account["id"], "discord", "999000111222333444", "solo")
    token = auth_mod.issue_session(account["id"])
    r = client.post("/auth/unlink/discord", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 400, r.text
    assert "last way" in r.text
    # unknown provider / not linked
    r = client.post("/auth/unlink/github", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code in (400, 404)


def test_unlink_second_way_in_works(client):
    _, account, token = register(client, _handle("twoways"))
    store_mod.link_provider(account["id"], "github", "424242", "ghuser")
    r = client.post("/auth/unlink/github", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200, r.text
    assert me(client, token).json()["providers"] == []
    assert len(me(client, token).json()["passkeys"]) == 1


def test_link_unconfigured_provider_503(client):
    _, _, token = register(client, _handle("linker"))
    r = client.post("/auth/link/discord", headers={"Authorization": f"Bearer {token}"},
                    follow_redirects=False)
    assert r.status_code == 503, r.text


def test_link_configured_provider_returns_json_authorize_url(client, monkeypatch):
    # the frontend calls link with fetch and navigates itself, so link
    # returns JSON, not a redirect (a 302 would be followed by fetch to
    # the provider's authorize page, which is not a navigation)
    _, _, token = register(client, _handle("linker2"))
    monkeypatch.setenv("DISCORD_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("DISCORD_CLIENT_SECRET", "test-client-secret")
    r = client.post("/auth/link/discord", headers={"Authorization": f"Bearer {token}"},
                    follow_redirects=False)
    assert r.status_code == 200, r.text
    url = r.json()["authorize_url"]
    assert url.startswith("https://discord.com/oauth2/authorize"), url
    assert "client_id=test-client-id" in url
    assert "state=" in url


# ---------- oauth callback machinery (exchange mocked) ----------

def _mock_exchange(monkeypatch, provider_user_id, username):
    monkeypatch.setattr(
        auth_mod, "_exchange_code",
        lambda provider, code: {"provider_user_id": provider_user_id,
                                "provider_username": username})


def test_oauth_login_creates_account_and_exchange_code(client, monkeypatch):
    _mock_exchange(monkeypatch, "777888999", "New Person")
    state = auth_mod._oauth_state("login", None, "github")
    r = client.get(f"/auth/github/callback?code=any&state={state}", follow_redirects=False)
    assert r.status_code == 302, r.text
    assert "auth_code=" in r.headers["location"]
    code = r.headers["location"].split("auth_code=")[1]
    r = client.post("/auth/session/exchange", json={"code": code})
    assert r.status_code == 200, r.text
    account, token = r.json()["account"], r.json()["session_token"]
    assert account["handle"] == "newperson"
    assert me(client, token).json()["providers"] == [
        {"provider": "github", "provider_user_id": "777888999",
         "provider_username": "New Person",
         "created_at": me(client, token).json()["providers"][0]["created_at"]}]
    # single-use: the same code again is refused, as is a bogus one
    assert client.post("/auth/session/exchange", json={"code": code}).status_code == 400
    assert client.post("/auth/session/exchange", json={"code": "bogus"}).status_code == 400
    # signing in again with the same provider id reopens the same account
    state = auth_mod._oauth_state("login", None, "github")
    r = client.get(f"/auth/github/callback?code=any&state={state}", follow_redirects=False)
    code = r.headers["location"].split("auth_code=")[1]
    r = client.post("/auth/session/exchange", json={"code": code})
    assert r.json()["account"]["id"] == account["id"]


def test_oauth_merge_offer_and_confirm(client, monkeypatch):
    snowflake = "555666777888999000"
    # account A owns the discord link (and a library row keyed by A)
    _, account_a, _ = register(client, _handle("merge_a"))
    store_mod.link_provider(account_a["id"], "discord", snowflake, "alice")
    store_mod.library_store("user", account_a["id"], "keepme", _png_bytes(),
                            None, None, None, None, None)
    # account B links the same discord id -> merge offer, not a link
    _, account_b, token_b = register(client, _handle("merge_b"))
    _mock_exchange(monkeypatch, snowflake, "alice")
    state = auth_mod._oauth_state("link", account_b["id"], "discord")
    r = client.get(f"/auth/discord/callback?code=any&state={state}", follow_redirects=False)
    assert r.status_code == 302, r.text
    assert "merge_token=" in r.headers["location"], r.headers["location"]
    merge_token = r.headers["location"].split("merge_token=")[1]
    # B has NOT gained the discord link yet
    assert me(client, token_b).json()["providers"] == []
    # confirm the merge as B: A's providers, library rows move; A is gone
    r = client.post("/auth/merge", json={"merge_token": merge_token},
                    headers={"Authorization": f"Bearer {token_b}"})
    assert r.status_code == 200, r.text
    assert r.json()["account"]["id"] == account_b["id"]
    assert store_mod.get_account(account_a["id"]) is None
    providers = me(client, token_b).json()["providers"]
    assert [p["provider"] for p in providers] == ["discord"]
    assert providers[0]["provider_user_id"] == snowflake
    # A's row moved to B; the merge token is spent
    r = client.get("/library?scope=user", headers={"Authorization": f"Bearer {token_b}"})
    assert r.status_code == 200, r.text
    assert [e["id"] for e in r.json()["entries"]] == ["keepme"]
    assert client.post("/auth/merge", json={"merge_token": merge_token},
                       headers={"Authorization": f"Bearer {token_b}"}).status_code == 400


# ---------- adopt ----------

def test_adopt_browser_id_rows(client):
    browser_id = "123456789012345678"
    store_mod.library_store("user", browser_id, "anon1", _png_bytes(),
                            None, None, None, None, None)
    store_mod.library_store("user", browser_id, "anon2", _png_bytes(),
                            None, None, None, None, None)
    _, _, token = register(client, _handle("adopter"))
    assert me(client, token).json()["account"]["handle"]
    r = client.post("/auth/adopt", json={"browser_id": browser_id},
                    headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200, r.text
    assert r.json() == {"adopted": 2}
    r = client.get("/library?scope=user", headers={"Authorization": f"Bearer {token}"})
    assert sorted(e["id"] for e in r.json()["entries"]) == ["anon1", "anon2"]
    # adopting again finds nothing left
    r = client.post("/auth/adopt", json={"browser_id": browser_id},
                    headers={"Authorization": f"Bearer {token}"})
    assert r.json() == {"adopted": 0}


# ---------- owner-id resolution: snowflake vs account id ----------

def test_owner_id_resolution_both_directions(client):
    snowflake = "111222333444555666"
    # discord-linked account: sees its snowflake-keyed rows
    _, account_d, token_d = register(client, _handle("discordlinked"))
    store_mod.link_provider(account_d["id"], "discord", snowflake, "duser")
    store_mod.library_store("user", snowflake, "snowrow", _png_bytes(),
                            None, None, None, None, None)
    store_mod.preset_save("user", snowflake, "snowpreset", "layer scanline bands 10 fade normal")
    r = client.get("/library?scope=user", headers={"Authorization": f"Bearer {token_d}"})
    assert [e["id"] for e in r.json()["entries"]] == ["snowrow"], r.text
    r = client.get("/library/snowrow", headers={"Authorization": f"Bearer {token_d}"})
    assert r.status_code == 200
    r = client.get("/presets/snowpreset", headers={"Authorization": f"Bearer {token_d}"})
    assert r.status_code == 200, r.text
    # passkey-only account: sees its account-keyed rows, NOT the snowflake rows
    _, account_p, token_p = register(client, _handle("passkeyonly"))
    store_mod.library_store("user", account_p["id"], "accrow", _png_bytes(),
                            None, None, None, None, None)
    r = client.get("/library?scope=user", headers={"Authorization": f"Bearer {token_p}"})
    assert [e["id"] for e in r.json()["entries"]] == ["accrow"], r.text
    r = client.get("/library/snowrow", headers={"Authorization": f"Bearer {token_p}"})
    assert r.status_code == 404
    # and the old snowflake paths still work unchanged, no session at all
    r = client.get(f"/library?scope=user&owner_id={snowflake}")
    assert [e["id"] for e in r.json()["entries"]] == ["snowrow"]
    r = client.get(f"/presets/snowpreset?user_id={snowflake}")
    assert r.status_code == 200
