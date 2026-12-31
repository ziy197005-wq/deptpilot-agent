"""Employee requests. Only authenticated humans can change workflow state."""
from datetime import date
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator


class Ticket(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    kind: Literal["leave", "expense", "gap", "helpful"]
    detail: str = Field(min_length=1, max_length=500)
    start: date | None = None
    end: date | None = None
    cents: int | None = Field(default=None, gt=0, le=100000000, strict=True)

    @model_validator(mode="after")
    def validate_fields(self):
        if self.kind == "leave":
            if not self.start or not self.end or self.start > self.end:
                raise ValueError("invalid dates")
        elif self.start or self.end:
            raise ValueError("unexpected dates")
        if (self.kind == "expense") != (self.cents is not None):
            raise ValueError("invalid amount")
        return self


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    action: Literal["approve", "reject", "resolve", "withdraw", "reopen"]
    note: str = Field(default="", max_length=240)


def work_router(access):
    router = APIRouter(prefix="/work")
    with access.db() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS tickets(
                id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT, department TEXT, kind TEXT,
                detail TEXT, start TEXT, end TEXT, cents INTEGER, status TEXT,
                created TEXT DEFAULT CURRENT_TIMESTAMP, reviewer TEXT, note TEXT, lead TEXT, lead_note TEXT);
        """)

    @router.get("")
    def inbox(request: Request):
        user = request.state.user
        with access.db() as db:
            lead = db.execute("SELECT name FROM leads WHERE department=?", (user.department,)).fetchone()
            admin = user.role == "admin"
            rows = db.execute("""SELECT * FROM tickets WHERE ? OR
                (department=? AND (actor=? OR (? AND status='lead')))
                ORDER BY id DESC""", (admin, user.department, user.name, bool(lead and lead[0]==user.name)))
            result = {"items":[dict(r) for r in rows], "user":user,
                      "lead":lead[0] if lead else None}
            if admin:
                result["stats"] = dict(db.execute("""SELECT operation,count(*) FROM audit
                    WHERE operation IN ('POST /v1/agent/chat','POST /v1/knowledge/search')
                    AND status=200 GROUP BY operation"""))
            return result

    @router.post("", status_code=201)
    def create(request: Request, body: Ticket):
        user = request.state.user
        state = {"gap":"open","helpful":"recorded"}.get(body.kind,"lead")
        with access.db() as db:
            if state == "lead":
                lead = db.execute("SELECT name FROM leads WHERE department=?", (user.department,)).fetchone()
                if user.role == "admin" or not lead or lead[0] == user.name:
                    raise HTTPException(409,"请先安排其他员工担任本部门负责人，审批人不得自批")
                if body.kind == "leave" and db.execute("""SELECT 1 FROM tickets
                    WHERE actor=? AND department=? AND kind='leave' AND status IN ('lead','admin','approved')
                    AND start<=? AND end>=?""",(user.name,user.department,body.end.isoformat(),
                                              body.start.isoformat())).fetchone():
                    raise HTTPException(409,"请假日期与已有申请重叠")
            number = db.execute("""INSERT INTO tickets(actor,department,kind,detail,start,end,cents,status)
                VALUES(?,?,?,?,?,?,?,?)""",(user.name,user.department,body.kind,body.detail,
                body.start and body.start.isoformat(),body.end and body.end.isoformat(),body.cents,state)).lastrowid
        request.state.target = f"{body.kind}/{number}"
        return {"id":number,"status":state}

    @router.post("/{number}")
    def decide(request: Request, number: int, body: Review):
        user = request.state.user
        action = body.action
        with access.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM tickets WHERE id=?", (number,)).fetchone()
            admin = user.role == "admin"
            if not row or (not admin and row["department"] != user.department):
                raise HTTPException(404,"找不到申请")
            own = user.name == row["actor"]
            state = row["status"]
            lead = db.execute("SELECT 1 FROM leads WHERE department=? AND name=?",
                              (row["department"],user.name)).fetchone()
            if own and action=="withdraw" and state in ("lead","admin","open"):
                new = "withdrawn"
            elif own and action=="reopen" and state=="resolved":
                new = "open"
            elif admin and state=="open" and action=="resolve":
                new = "resolved"
            elif not own and action in ("approve","reject") and (
                (state=="lead" and lead) or (state=="admin" and admin)):
                if not db.execute("SELECT 1 FROM members WHERE name=? AND department=? AND status='active'",
                                  (row["actor"],row["department"])).fetchone():
                    raise HTTPException(409,"申请人已停用或调岗")
                new = "rejected" if action=="reject" else "admin" if state=="lead" else "approved"
            else:
                raise HTTPException(409,"无权处理或状态已变化，请刷新")
            if action in ("resolve","reject") and not body.note:
                raise HTTPException(422,"请填写处理说明")
            if state=="lead" and action=="approve":
                db.execute("UPDATE tickets SET status=?,lead=?,lead_note=? WHERE id=?",
                           (new,user.name,body.note,number))
            else:
                db.execute("UPDATE tickets SET status=?,reviewer=?,note=? WHERE id=?",
                           (new,user.name,body.note,number))
        request.state.target = f"{number}/{action}"
        return {"status":new}

    return router
