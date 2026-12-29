from __future__ import annotations

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from jarvis.devices.api import register_device_routes
from jarvis.devices.manager import DeviceManager, parse_pairing_payload
from jarvis.devices.security import DeviceSecurityError, decrypt_json, encrypt_json
from jarvis.devices.sync import SyncEngine
from jarvis.memory.db import Database
from jarvis.memory.store import MemoryStore
from jarvis.memory.vector import EmbeddingEngine


def test_pairing_and_aes_gcm_roundtrip(tmp_path):
    manager = DeviceManager(tmp_path)
    pairing = manager.pair("http://127.0.0.1:8765", name="PC")
    values = parse_pairing_payload(pairing.payload)
    assert values["token"] == pairing.token
    manager.register(pairing.token, "phone-test", "Phone")
    record = manager.get("phone-test")
    assert record is not None
    assert not record.commands_allowed and not record.memory_allowed
    manager.set_permissions("phone-test", commands=True, memory=True)
    encrypted = encrypt_json({"hello": "мир"}, pairing.token, "phone-test", associated_data="jarvis-device-v1")
    assert decrypt_json(encrypted, pairing.token, "phone-test", associated_data="jarvis-device-v1") == {"hello": "мир"}
    with pytest.raises(DeviceSecurityError):
        decrypt_json(encrypted + "x", pairing.token, "phone-test", associated_data="jarvis-device-v1")


async def test_sync_is_idempotent_and_memory_is_opt_in(tmp_path):
    db = Database(tmp_path / "sync.db")
    await db.connect()
    memory = MemoryStore(db, EmbeddingEngine(False))
    manager = DeviceManager(tmp_path)
    pairing = manager.pair("http://127.0.0.1:8765")
    manager.register(pairing.token, "phone-sync")
    sync = SyncEngine(db, manager, memory)
    entry = {"event_id": "phone-fact-1", "kind": "fact", "text": "walk the dog", "meta": {}}
    with pytest.raises(DeviceSecurityError):
        await sync.import_memory("phone-sync", [entry])
    manager.set_permissions("phone-sync", memory=True)
    first = await sync.import_memory("phone-sync", [entry])
    second = await sync.import_memory("phone-sync", [entry])
    assert first["added"] == 1
    assert second["skipped"] == 1
    assert len(await memory.list_facts()) == 1

    fact_id = (await memory.list_facts())[0]["id"]
    assert await sync.export_memory("phone-sync") == []
    await sync.grant_fact(fact_id, "phone-sync", allowed=True)
    exported = await sync.export_memory("phone-sync")
    assert len(exported) == 1 and exported[0]["text"] == "walk the dog"
    await db.close()


async def test_device_command_requires_encryption_and_is_idempotent(tmp_path):
    db = Database(tmp_path / "api.db")
    await db.connect()
    memory = MemoryStore(db, EmbeddingEngine(False))
    manager = DeviceManager(tmp_path)
    pairing = manager.pair("http://127.0.0.1:8765")
    manager.register(pairing.token, "phone-api")
    manager.set_permissions("phone-api", commands=True)
    sync = SyncEngine(db, manager, memory)
    calls = []

    async def handler(action, payload, record):
        calls.append((action, payload["event_id"], record.id))
        return "done"

    app = FastAPI()
    router = APIRouter()
    register_device_routes(router, manager, sync, command_handler=handler)
    app.include_router(router)
    client = TestClient(app)
    headers = {
        "Authorization": f"Bearer {pairing.token}",
        "X-Jarvis-Device": "phone-api",
        "X-Jarvis-Encrypted": "1",
    }
    payload = {"command": "status", "event_id": "event-1"}
    body = {"payload": encrypt_json(payload, pairing.token, "phone-api", associated_data="jarvis-device-v1")}
    response = client.post("/api/devices/command", headers=headers, json=body)
    assert response.status_code == 200
    assert len(calls) == 1
    duplicate = client.post("/api/devices/command", headers=headers, json=body)
    assert duplicate.status_code == 200 and len(calls) == 1
    plaintext = client.post(
        "/api/devices/command",
        headers={"Authorization": f"Bearer {pairing.token}", "X-Jarvis-Device": "phone-api"},
        json=payload,
    )
    assert plaintext.status_code == 403 and len(calls) == 1
    await db.close()


def test_status_is_read_only_before_command_permission(tmp_path):
    import asyncio

    db = Database(tmp_path / "status.db")
    asyncio.run(db.connect())
    memory = MemoryStore(db, EmbeddingEngine(False))
    manager = DeviceManager(tmp_path)
    pairing = manager.pair("http://127.0.0.1:8765")
    manager.register(pairing.token, "phone-read")
    sync = SyncEngine(db, manager, memory)
    calls = []

    async def handler(action, payload, record):
        calls.append(action)
        return "ok"

    app = FastAPI()
    router = APIRouter()
    register_device_routes(router, manager, sync, command_handler=handler)
    app.include_router(router)
    client = TestClient(app)
    headers = {
        "Authorization": f"Bearer {pairing.token}",
        "X-Jarvis-Device": "phone-read",
        "X-Jarvis-Encrypted": "1",
    }

    def encrypted(payload):
        return {
            "payload": encrypt_json(
                payload, pairing.token, "phone-read", associated_data="jarvis-device-v1"
            )
        }

    status = client.post(
        "/api/devices/command",
        headers=headers,
        json=encrypted({"command": "status", "event_id": "status-1"}),
    )
    assert status.status_code == 200
    assert calls == ["status"]
    chat = client.post(
        "/api/devices/command",
        headers=headers,
        json=encrypted({"command": "chat", "text": "hello", "event_id": "chat-1"}),
    )
    assert chat.status_code == 403
    assert calls == ["status"]
    asyncio.run(db.close())


def test_remote_plain_http_is_refused_before_authentication(tmp_path):
    import asyncio

    db = Database(tmp_path / "transport.db")
    asyncio.run(db.connect())
    manager = DeviceManager(tmp_path)
    pairing = manager.pair("https://pc.example")
    manager.register(pairing.token, "phone-remote")
    app = FastAPI()
    router = APIRouter()
    register_device_routes(router, manager, SyncEngine(db, manager))
    app.include_router(router)
    client = TestClient(app, client=("192.0.2.10", 50000))
    response = client.post(
        "/api/devices/register",
        json={"token": pairing.token, "device_id": "phone-remote"},
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "Remote device access requires HTTPS/VPN"
    asyncio.run(db.close())
