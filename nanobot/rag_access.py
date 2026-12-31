"""Local password accounts, department scope, deletion approvals and audit metadata."""
import hashlib
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from nanobot.agent.tools.knowledge import KnowledgeSearchTool
from nanobot.agent.tools._versions import history
from nanobot.rag_knowledge import read_document, valid_name

APPROVAL_TTL = "+15 minutes"


@dataclass(frozen=True)
class User:
    name: str
    department: str
    role: str

    def profile(self, name):
        return name if self.role == "admin" else f"user:{self.name}:{name}"

    def tools(self, settings):
        if self.role == "reader":
            return settings.model_copy(update={"allowed_tools": [
                t for t in settings.allowed_tools if t == "knowledge_search"
            ]})
        return settings


ADMIN = User("admin", "默认", "admin")
LABEL = r"^[a-zA-Z0-9_一-鿿-]{1,32}$"


COOKIE = "nanobot_login"
SESSION_SECONDS = 8 * 3600


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(pattern=LABEL)
    password: str = Field(min_length=10, max_length=128, repr=False)


class Registration(Credentials):
    department: str = Field(pattern=LABEL)


class Permissions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    department: str = Field(pattern=LABEL)
    role: Literal["reader", "editor"]
    action: Literal["approve", "update", "enable"]


def password_hash(password, salt=None):
    salt = salt or secrets.token_hex(16)
    key = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 600_000)
    return salt + ":" + key.hex()


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["approve", "reject"]


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class Access:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.path = self.root / ".rag-state" / "access.sqlite3"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS file_intent (
                    id INTEGER PRIMARY KEY CHECK(id=1), department TEXT, document TEXT,
                    revision TEXT, actor TEXT, start TEXT, end TEXT, approval INTEGER, temporary TEXT);
                CREATE TABLE IF NOT EXISTS leads(department TEXT PRIMARY KEY, name TEXT UNIQUE);
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, expires INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS approvals (
                    id INTEGER PRIMARY KEY, actor TEXT, department TEXT, document TEXT, revision TEXT,
                    created TEXT DEFAULT CURRENT_TIMESTAMP, status TEXT DEFAULT 'pending');
                CREATE TABLE IF NOT EXISTS audit (
                    id INTEGER PRIMARY KEY, created TEXT DEFAULT CURRENT_TIMESTAMP,
                    request_id TEXT, actor TEXT, department TEXT, operation TEXT,
                    target TEXT, status INTEGER, elapsed_ms INTEGER, tools TEXT);
            """)
            db.execute("BEGIN IMMEDIATE")
            if not any(c["name"] == "reason" for c in db.execute("PRAGMA table_info(approvals)")):
                db.execute("ALTER TABLE approvals ADD COLUMN reason TEXT NOT NULL DEFAULT ''")
            legacy = any(c["name"] == "token_hash" for c in db.execute("PRAGMA table_info(members)"))
            if legacy:
                db.execute("ALTER TABLE members RENAME TO old_members")
            db.execute("""CREATE TABLE IF NOT EXISTS members (
                name TEXT PRIMARY KEY, department TEXT NOT NULL, role TEXT NOT NULL,
                password_hash TEXT, status TEXT NOT NULL, failures INTEGER DEFAULT 0,
                blocked_until INTEGER DEFAULT 0)""")
            if legacy:
                db.execute("""INSERT INTO members(name, department, role, status)
                           SELECT name, department, role, CASE active WHEN 1 THEN 'reset' ELSE 'disabled' END
                           FROM old_members""")
                db.execute("DROP TABLE old_members")
                db.execute("UPDATE approvals SET status='revoked' WHERE status='pending'")
        self.pending_file = True
        self.reconcile()

    def prepare(self, department, name, revision, actor, start=None, end=None, approval=None, temporary=None):
        """Only one writer is admitted. Keep metadata, never copy department text here."""
        with self.db() as db:
            db.execute("INSERT INTO file_intent VALUES(1,?,?,?,?,?,?,?,?)",
                       (department,name,revision,actor,start,end,approval,temporary))
        self.pending_file = True

    def reconcile(self):
        """Repair metadata after interruption. Never replay a filesystem deletion."""
        with self.db() as db:
            row = db.execute("SELECT * FROM file_intent").fetchone()
            if row:
                name = row["document"]
                if not valid_name(name):
                    raise ValueError("Invalid pending document")
                path = self.workspace(row["department"]) / "knowledge" / name
                # A crash between link() and unlink() leaves our own second link.
                temp = row["temporary"]
                if temp and temp.startswith(".upload-") and Path(temp).name == temp:
                    staged = path.parent / temp
                    if (staged.exists() and not staged.is_symlink() and path.exists()
                            and not path.is_symlink() and staged.samefile(path)):
                        staged.unlink()
                if row["approval"] is not None:
                    if not path.exists():
                        db.execute("UPDATE approvals SET status='approved' WHERE id=? AND status='pending'",
                                   (row["approval"],))
                elif path.exists() and read_document(path)[1] == row["revision"]:
                    with history(path.parent) as versions:
                        current = versions.execute("""SELECT revision,author,start,end FROM versions
                            WHERE name=? ORDER BY id DESC LIMIT 1""", (name,)).fetchone()
                        info = (row["revision"],row["actor"],row["start"],row["end"])
                        if not current or tuple(current) != info:
                            versions.execute("""INSERT INTO versions(name,content,revision,author,start,end)
                                VALUES(?,?,?,?,?,?)""", (name,path.read_bytes(),*info))
                    db.execute("""UPDATE approvals SET status='stale' WHERE department=? AND document=?
                               AND status='pending'""", (row["department"],name))
                db.execute("DELETE FROM file_intent")
        self.pending_file = False

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.path, timeout=2)) as conn, conn:
            conn.row_factory = sqlite3.Row
            yield conn

    def has_admin(self):
        with self.db() as db:
            return db.execute("SELECT 1 FROM members WHERE name='admin'").fetchone() is not None

    def set_admin(self, password):
        Credentials(name="admin", password=password)
        with self.db() as db:
            db.execute("""INSERT OR REPLACE INTO members(name,department,role,password_hash,status)
                          VALUES('admin',?,'admin',?,'active')""", (ADMIN.department, password_hash(password)))
            self.invalidate(db, ADMIN.name)

    @staticmethod
    def invalidate(db, name):
        db.execute("DELETE FROM leads WHERE name=?", (name,))
        db.execute("DELETE FROM sessions WHERE name=?", (name,))
        db.execute("UPDATE approvals SET status='revoked' WHERE actor=? AND status='pending'", (name,))

    def register(self, body):
        if body.name.casefold() in ("admin", "anonymous") or not body.password.strip():
            raise HTTPException(422, "用户名保留或密码无效")
        encoded = password_hash(body.password)
        with self.db() as db:
            inserted = db.execute("""INSERT INTO members(name,department,role,password_hash,status)
                VALUES(?,?,'reader',?,'pending') ON CONFLICT(name) DO UPDATE SET
                department=excluded.department,role='reader',password_hash=excluded.password_hash,
                status='pending',failures=0,blocked_until=0 WHERE members.status='reset'""",
                (body.name, body.department, encoded))
            if not inserted.rowcount:
                raise HTTPException(409, "用户名已使用，请登录或联系管理员")

    def login(self, body, previous=None):
        now = int(time.time())
        with self.db() as db:
            row = db.execute("SELECT * FROM members WHERE name=?", (body.name,)).fetchone()
            if row and row["blocked_until"] > now:
                raise HTTPException(429, "尝试次数过多，请稍后再试")
            stored = row["password_hash"] if row else None
            candidate = password_hash(body.password, stored.split(":")[0] if stored else None)
            if not stored or not secrets.compare_digest(candidate, stored):
                if stored:
                    db.execute("""UPDATE members SET
                        blocked_until=CASE WHEN failures>=4 THEN ? ELSE 0 END,
                        failures=(failures+1)%5 WHERE name=?""", (now+60,body.name))
                    db.commit()
                raise HTTPException(401, "用户名或密码不正确")
            if row["status"] != "active":
                raise HTTPException(403, {"pending":"账号待管理员审核", "rejected":"注册未通过，请联系管理员"}
                                    .get(row["status"], "账号已停用"))
            sid = secrets.token_urlsafe(32)
            row = db.execute("""UPDATE members SET failures=0,blocked_until=0
                WHERE name=? AND password_hash=? AND status='active' RETURNING name,department,role""",
                (body.name, stored)).fetchone()
            if not row:
                raise HTTPException(401, "账号已更新，请重新登录")
            db.execute("DELETE FROM sessions WHERE expires<=? OR id=?", (now, digest(previous or "")))
            db.execute("INSERT INTO sessions VALUES(?,?,?)", (digest(sid), body.name, now+SESSION_SECONDS))
            return User(row["name"], row["department"], row["role"]), sid

    def authenticate(self, request):
        sid = request.cookies.get(COOKIE)
        if sid:
            with self.db() as db:
                user = db.execute("""SELECT m.name,m.department,m.role FROM members m JOIN sessions s
                    ON m.name=s.name WHERE s.id=? AND s.expires>? AND m.status='active'""",
                    (digest(sid), int(time.time()))).fetchone()
            if user:
                return User(**user)
        raise HTTPException(401, "请先登录或重新登录")

    def workspace(self, department):
        path = self.root
        if department != ADMIN.department:
            path = path / ".departments" / digest(department) / "workspace"
        folder = path / "knowledge"
        if folder.resolve() != folder or folder.is_symlink():
            raise HTTPException(403, "知识库目录不能是链接")
        if department != ADMIN.department:
            folder.mkdir(parents=True, exist_ok=True)
        return path

    def audit(self, request, request_id, status, elapsed):
        user = getattr(request.state, "user", User("anonymous", "", ""))
        route = getattr(request.scope.get("route"), "path", "unknown")
        # Included routers may expose their local template without the API prefix.
        # Keep the template instead of logging user-supplied path parameters.
        if route.startswith("/") and not route.startswith("/v1/"):
            route = "/v1" + route
        with self.db() as db:
            db.execute("""INSERT INTO audit(request_id,actor,department,operation,target,status,elapsed_ms,tools)
                       VALUES (?,?,?,?,?,?,?,?)""",
                       (request_id, user.name, user.department, request.method + " " + route,
                        getattr(request.state, "target", ""), status, elapsed,
                        ",".join(getattr(request.state, "tools", []))))
            db.execute("DELETE FROM audit WHERE id <= (SELECT max(id)-2000 FROM audit)")

    def submit(self, user, name, revision, reason=""):
        with self.db() as db:
            self.expire(db)
            existing = db.execute("""SELECT id FROM approvals WHERE actor=? AND document=?
                                  AND revision=? AND status='pending'""", (user.name, name, revision)).fetchone()
            number = existing["id"] if existing else db.execute(
                "INSERT INTO approvals(actor,department,document,revision,reason) VALUES(?,?,?,?,?)",
                (user.name, user.department, name, revision, reason)).lastrowid
            return dict(db.execute("""SELECT id, status, datetime(created, ?) AS expires_at
                                    FROM approvals WHERE id=?""", (APPROVAL_TTL, number)).fetchone())

    @staticmethod
    def expire(db):
        db.execute("""UPDATE approvals SET status='expired'
                   WHERE status='pending' AND datetime(created, ?)<=datetime('now')""", (APPROVAL_TTL,))

    def decide(self, number, action):
        with self.db() as db:
            self.expire(db)
            row = db.execute("SELECT * FROM approvals WHERE id=? AND status='pending'", (number,)).fetchone()
            if not row:
                raise HTTPException(409, "申请已处理、已过期或不存在")
            state = "rejected"
            if action == "approve":
                if not valid_name(row["document"]):
                    raise HTTPException(422, "无效文件名")
                path = self.workspace(row["department"]) / "knowledge" / row["document"]
                state = "stale"
                if path.exists() and read_document(path)[1] == row["revision"]:
                    db.commit()
                    self.prepare(row["department"],row["document"],row["revision"],row["actor"],approval=number)
                    path.unlink()
                    state = "approved"
                    db.execute("DELETE FROM file_intent")
            db.execute("UPDATE approvals SET status=? WHERE id=?", (state, number))
        self.pending_file = False
        if state == "stale":
            raise HTTPException(409, "文档已变更或移除，申请已失效")
        return {"status": state}


def account_router(access):
    router = APIRouter(prefix="/v1/auth")

    @router.post("/register", status_code=201)
    def register(body: Registration, request: Request):
        access.register(body)
        request.state.target = body.name
        return {"status": "pending"}

    @router.post("/login")
    def login(request: Request, response: Response, body: Credentials):
        user, sid = access.login(body, request.cookies.get(COOKIE))
        request.state.user = user
        response.set_cookie(COOKIE, sid, max_age=SESSION_SECONDS, httponly=True, samesite="strict",
                            secure=request.url.scheme == "https", path="/")
        return user

    @router.post("/logout")
    def logout(request: Request, response: Response):
        with access.db() as db:
            db.execute("DELETE FROM sessions WHERE id=?", (digest(request.cookies.get(COOKIE, "")),))
        response.delete_cookie(COOKIE)
        return {"logged_out": True}

    return router


def require_admin(request: Request):
    if request.state.user != ADMIN:
        raise HTTPException(403, "仅管理员可操作")


def admin_router(access):
    router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])

    @router.get("/users")
    def users():
        with access.db() as db:
            return [dict(r) for r in db.execute("""SELECT name,department,role,status,password_hash IS NULL AS needs_reset,
                name IN (SELECT name FROM leads) AS is_lead FROM members
                WHERE role!='admin' ORDER BY status='pending' DESC,name""")]

    @router.put("/lead/{name}")
    def lead(request: Request, name: str, enabled: bool):
        with access.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT department FROM members WHERE name=? AND status='active' AND role!='admin'",
                             (name,)).fetchone()
            if not row:
                raise HTTPException(409,"请选择在职成员")
            if enabled:
                db.execute("INSERT OR REPLACE INTO leads VALUES(?,?)", (row[0], name))
            else:
                db.execute("DELETE FROM leads WHERE name=?", (name,))
        request.state.target = f"{name}/{enabled}"
        return {"enabled":enabled}

    @router.put("/users/{name}")
    def assign(request: Request, name: str, body: Permissions):
        required = {"approve":"pending", "update":"active", "enable":"disabled"}[body.action]
        with access.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if body.action == "update" and db.execute(
                "SELECT 1 FROM members WHERE name=? AND status='active' AND department=? AND role=?",
                (name, body.department, body.role),
            ).fetchone():
                request.state.target = f"{name}/unchanged"
                return {"status":"active", "changed":False}
            result = db.execute("""UPDATE members SET role=?,department=?,status='active'
                WHERE name=? AND role!='admin' AND status=? AND password_hash IS NOT NULL""",
                (body.role, body.department, name, required))
            if not result.rowcount:
                raise HTTPException(409, "账号状态已变化，请刷新后重试")
            access.invalidate(db, name)
        request.state.target = f"{name}/{body.action}/{body.department}/{body.role}"
        return {"status":"active"}

    @router.post("/users/{name}/{action}")
    def change(request: Request, name: str, action: Literal["reject", "disable", "reset"]):
        state = {"reject":"rejected","disable":"disabled","reset":"reset"}[action]
        with access.db() as db:
            result = db.execute("""UPDATE members SET status=?,
                  password_hash=CASE WHEN ?='reset' THEN NULL ELSE password_hash END
                  WHERE name=? AND role!='admin' AND
                  (?='reset' OR (?='reject' AND status='pending') OR (?='disable' AND status='active'))""",
                  (state,action,name,action,action,action))
            if not result.rowcount:
                raise HTTPException(409, "账号状态已变化，请刷新后重试")
            access.invalidate(db, name)
        request.state.target = f"{name}/{action}"
        return {"status":state}

    @router.get("/approvals")
    def approvals():
        with access.db() as db:
            access.expire(db)
            return [dict(r) for r in db.execute("""SELECT *, datetime(created, ?) AS expires_at FROM approvals
                   ORDER BY status='pending' DESC, id DESC LIMIT 100""", (APPROVAL_TTL,))]

    @router.post("/approvals/{number}")
    def decide(request: Request, number: int, body: Decision):
        request.state.target = f"{number}/{body.action}"
        if body.action == "approve" and ("knowledge_search" not in request.state.settings.allowed_tools
                                         or not KnowledgeSearchTool.enabled(request.state.ctx)):
            raise HTTPException(403, "知识库已停用，不能批准删除")
        return access.decide(number, body.action)

    @router.get("/audit")
    def audit(q: str = Query("", max_length=128), errors: bool = False):
        with access.db() as db:
            return [dict(r) for r in db.execute("""
                SELECT * FROM audit WHERE (NOT :errors OR status>=400)
                  AND (:q='' OR instr(lower(actor), :q) OR instr(lower(department), :q)
                       OR instr(lower(operation), :q) OR instr(lower(target), :q)
                       OR instr(lower(request_id), :q) OR instr(lower(tools), :q))
                ORDER BY id DESC LIMIT 100""", {"q": q.strip().lower(), "errors": errors})]

    return router
