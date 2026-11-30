"""API 層測試：帳號、資料隔離（NFR-04）、任務管理、綁定前置條件。"""
from fastapi.testclient import TestClient

from app import db
from app.main import app


def make_client(email):
    c = TestClient(app)
    r = c.post("/api/auth/register", json={"email": email, "password": "password123", "name": "測試"})
    assert r.status_code == 200, r.text
    return c


def add_meeting(user_id):
    mid = db.new_id()
    db.insert("meetings", {"id": mid, "user_id": user_id, "title": "週會", "meeting_date": "2026-11-30",
                           "status": "COMPLETED", "stage": "完成", "transcript": "逐字稿",
                           "summary_json": db.dumps({"overview": "總結", "key_points": [], "decisions": [], "open_issues": []}),
                           "created_at": db.now()})
    return mid


def test_register_validation_and_login():
    with TestClient(app) as c:
        assert c.post("/api/auth/register", json={"email": "bad", "password": "password123"}).status_code == 400
        assert c.post("/api/auth/register", json={"email": "x@y.co", "password": "short"}).status_code == 400
        assert c.post("/api/auth/register", json={"email": "x@y.co", "password": "password123"}).status_code == 200
        assert c.post("/api/auth/register", json={"email": "X@y.co", "password": "password123"}).status_code == 409
        assert c.post("/api/auth/login", json={"email": "x@y.co", "password": "wrong-pass"}).status_code == 401
        assert c.post("/api/auth/login", json={"email": "x@y.co", "password": "password123"}).status_code == 200
        row = db.one("SELECT password_hash FROM users WHERE email = 'x@y.co'")
        assert "password123" not in row["password_hash"]  # NFR-03：不存明文


def test_requires_login():
    with TestClient(app) as c:
        assert c.get("/api/meetings").status_code == 401
        assert c.get("/api/tasks").status_code == 401


def test_other_user_cannot_access_meeting():
    with TestClient(app):
        a, b = make_client("owner@x.co"), make_client("other@x.co")
        uid = a.get("/api/me").json()["id"]
        mid = add_meeting(uid)
        assert a.get(f"/api/meetings/{mid}").status_code == 200
        assert b.get(f"/api/meetings/{mid}").status_code == 404
        assert b.delete(f"/api/meetings/{mid}").status_code == 404
        assert b.post(f"/api/meetings/{mid}/send-line").status_code == 404


def test_task_crud_filters_and_delete_cascade():
    with TestClient(app):
        c = make_client("tasks@x.co")
        mid = add_meeting(c.get("/api/me").json()["id"])
        t = c.post("/api/tasks", json={"content": "寫測試", "owner": "仕祁", "due_date": "2000-01-01", "meeting_id": mid}).json()
        c.post("/api/tasks", json={"content": "無期限任務"})
        assert c.patch(f"/api/tasks/{t['id']}", json={"status": "doing"}).json()["status"] == "doing"
        assert c.patch(f"/api/tasks/{t['id']}", json={"status": "bad"}).status_code == 400
        assert [x["content"] for x in c.get("/api/tasks?due=overdue").json()] == ["寫測試"]
        assert [x["content"] for x in c.get("/api/tasks?due=none").json()] == ["無期限任務"]
        assert [x["content"] for x in c.get("/api/tasks?owner=仕祁").json()] == ["寫測試"]
        assert c.delete(f"/api/meetings/{mid}").status_code == 200
        assert [x["content"] for x in c.get("/api/tasks").json()] == ["無期限任務"]  # 會議刪除，相關任務一起刪


def test_send_requires_binding_then_succeeds_in_mock():
    with TestClient(app):
        c = make_client("line@x.co")
        mid = add_meeting(c.get("/api/me").json()["id"])
        assert c.post(f"/api/meetings/{mid}/send-line").status_code == 409
        assert c.put("/api/bindings/line", json={"target": "abc"}).status_code == 400
        assert c.put("/api/bindings/line", json={"target": "C" + "a" * 32}).status_code == 200
        assert c.post(f"/api/meetings/{mid}/send-line").status_code == 202
        assert c.post("/api/tasks/calendar", json={"task_ids": ["x"]}).status_code == 409
