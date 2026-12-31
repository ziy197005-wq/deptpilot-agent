"""Authenticated management of the local retrieval corpus. Never registered as Agent tools."""
import asyncio
import hashlib
import os
import re
import stat
import tempfile
from datetime import date
from nanobot.agent.tools._versions import history, inactive
from collections import Counter
from contextlib import closing
from itertools import islice
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from nanobot.agent.tools._local_memory import room_for_model
from nanobot.utils.document import open_document_line_source
from nanobot.agent.tools.knowledge import (
    MAX_BYTES, MAX_CHUNKS, MAX_TOTAL_BYTES, KnowledgeSearchTool, _passages, _rank, _tokens,
)

NAME = re.compile(r"[^\W_][\w .()（）-]{0,112}\.(txt|md)", re.I)
DEVICE = re.compile(r"(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])", re.I)


class DeletionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    reason: str = Field(min_length=1, max_length=160)


def valid_name(name):
    return NAME.fullmatch(name) and not DEVICE.fullmatch(
        name.split(".")[0].rstrip()
    )


def normal_file(path):
    info = path.lstat()
    return (stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def read_document(path):
    if not path.exists():
        raise HTTPException(404, "文档不存在，请刷新列表")
    if not normal_file(path):
        raise HTTPException(403, "不支持链接或特殊文件")
    with path.open("rb") as f:
        data = f.read(MAX_BYTES + 1)
    return decode(data), hashlib.sha256(data).hexdigest()


def decode(data):
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "单文件不能超过 256 KiB")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(422, "请将文档保存为 UTF-8 编码") from None
    if "\x00" in text:
        raise HTTPException(422, "仅支持纯文本")
    return text


async def read_upload(request, limit):
    data = bytearray()
    async for block in request.stream():
        if len(data) + len(block) > limit:
            raise HTTPException(413, f"文件不能超过 {limit // 1024} KiB")
        data.extend(block)
    return data


def extract_draft(data, suffix):
    lines = []
    size = 0
    try:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / ("input" + suffix)
            path.write_bytes(data)
            with closing(open_document_line_source(path)) as source:
                if source.continuation:
                    raise HTTPException(413, "PDF 超过 100 页，请分拆导入")
                for line in source.lines:
                    text = line.text
                    if suffix == ".pdf" and not line.searchable and text:
                        text = "# " + text.strip("- ")
                    size += len(text.encode()) + bool(lines)
                    if size > MAX_BYTES:
                        raise HTTPException(413, "提取文本超过 256 KiB，请分拆导入")
                    lines.append(text)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(422, "无法解析文档，请检查格式、加密状态和文件完整性") from None
    if not lines or not any(s.strip() for s in lines):
        raise HTTPException(422, "未提取到文本，扫描件请先进行 OCR")
    return {"text": "\n".join(lines)}


def normalized(text):
    return text.replace("\r\n", "\n").replace("\r", "\n").strip()


class Search(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    query: str = Field(min_length=1, max_length=256)
    limit: int = Field(default=3, ge=1, le=5)


def knowledge_router(config, access):
    def directory(request: Request):
        ctx, settings = request.state.ctx, request.state.settings
        if "knowledge_search" not in settings.allowed_tools or not KnowledgeSearchTool.enabled(ctx):
            raise HTTPException(403, "知识库未启用")
        root = Path(ctx.workspace).resolve() / "knowledge"
        if root.is_symlink() or root.resolve() != root:
            raise HTTPException(403, "知识库目录不能是链接")
        root.mkdir(parents=True, exist_ok=True)
        return root

    def edit(request: Request):
        if request.state.user.role == "reader":
            raise HTTPException(403, "只读用户不能修改知识库")

    def target(request: Request, name: str, root=Depends(directory)):
        if not valid_name(name):
            raise HTTPException(422, "请使用中文、字母或数字开头的 .md 或 .txt 文件名")
        request.state.target = name
        return root / name

    def check_version(path, revision):
        if not revision or read_document(path)[1] != revision:
            raise HTTPException(409, "文件已变化或同名文件已存在，请刷新后重新选择")

    router = APIRouter(prefix="/knowledge", dependencies=[Depends(directory)])
    @router.post("/extract", dependencies=[Depends(edit)])
    async def extract(request: Request, format: str):
        if format not in {"docx", "pdf"}:
            raise HTTPException(422, "仅支持 PDF 和 DOCX")
        data = await read_upload(request, 8 * 1024 * 1024)
        return await asyncio.to_thread(extract_draft, data, "." + format)

    @router.get("/documents")
    def documents(request: Request, root=Depends(directory)):
        ctx = request.state.ctx
        _, chunks, skipped = KnowledgeSearchTool.create(ctx)._read_chunks()
        counts = Counter(c["source"] for c in chunks)
        excluded = inactive(root)
        items = [{"name": p.name, "bytes": p.stat().st_size, "chunks": counts[f"knowledge/{p.name}"],
                  "inactive": p.name in excluded}
                 for p in sorted(root.iterdir()) if valid_name(p.name) and normal_file(p)
                 and (request.state.user.role!="reader" or p.name not in excluded)]
        return {"items": items, "chunks": len(chunks), "skipped": skipped, "user": request.state.user,
                "chunk_size": config.knowledge_chunk_size, "overlap": config.knowledge_chunk_overlap,
                "strategy": config.knowledge_chunk_strategy,
                "headings": config.knowledge_headings,
                "persistent": bool(ctx.config.file.knowledge_embedding and os.getenv("NANOBOT_RAG_PASSWORD"))}

    @router.get("/document")
    def preview(request: Request, path=Depends(target)):
        if path.name in inactive(path.parent):
            edit(request)
        text, revision = read_document(path)
        with history(path.parent) as db:
            dates = db.execute("SELECT start,end FROM versions WHERE name=? ORDER BY id DESC LIMIT 1",
                               (path.name,)).fetchone()
        return {"name": path.name, "revision": revision, "text": text, **(dict(dates) if dates else {}),
                "chunks": list(islice(_passages(path.name, text, config), MAX_CHUNKS))}

    @router.get("/versions", dependencies=[Depends(edit)])
    def versions(root=Depends(directory), number: int | None = None, before: int | None = None):
        with history(root) as db:
            if number is None:
                return [dict(row) for row in db.execute("""SELECT id,name,author,created,start,end FROM versions
                    WHERE (? IS NULL OR id<?) ORDER BY id DESC LIMIT 100""", (before,before))]
            row = db.execute("SELECT name,content FROM versions WHERE id=?", (number,)).fetchone()
            if not row:
                raise HTTPException(404,"版本不存在")
            return {"name":row["name"],"text":decode(row["content"])}

    @router.put("/document", dependencies=[Depends(edit)])
    async def save(request: Request, revision: str | None = None, path=Depends(target),
                   start: date | None = None, end: date | None = None):
        if start and end and start>end:
            raise HTTPException(422,"失效日不能早于生效日")
        data = await read_upload(request, MAX_BYTES)
        from anyio import to_thread
        return await to_thread.run_sync(write_document, path, revision, data, request.state.user, start, end)

    def write_document(path, revision, data, user, start, end):
        text = decode(data)
        if not text.strip():
            raise HTTPException(422, "文档内容不能为空")
        if revision or os.path.lexists(path):
            check_version(path, revision)
        total = len(data)
        count = sum(1 for _ in _passages(path.name, text, config))
        if not count:
            raise HTTPException(422, "请在标题下添加正文")
        canonical = normalized(text)
        for other in path.parent.iterdir():
            if (other == path or other.name.startswith(".") or other.suffix.lower() not in {".md", ".txt"}
                    or not normal_file(other)):
                continue
            total += other.stat().st_size
            if total > MAX_TOTAL_BYTES:
                raise HTTPException(413, "保存后将超过知识库 1 MiB 读取上限")
            content, _ = read_document(other)
            if normalized(content) == canonical:
                raise HTTPException(409, f"内容与「{other.name}」重复，请修改或使用已有文档")
            count += sum(1 for _ in _passages(other.name, content, config))
        if count > MAX_CHUNKS:
            raise HTTPException(413, "保存后将超过 5000 个分块")
        new_revision = hashlib.sha256(data).hexdigest()
        with history(path.parent) as db:
            insert = "INSERT INTO versions(name,revision,content,author,start,end) VALUES(?,?,?,?,?,?)"
            if revision and not db.execute("SELECT 1 FROM versions WHERE name=? AND revision=?",
                                           (path.name,revision)).fetchone():
                db.execute(insert,(path.name,revision,path.read_bytes(),"迁移前",None,None))
            db.commit()
            f = tempfile.NamedTemporaryFile(dir=path.parent, prefix=".upload-", delete=False)
            tmp = Path(f.name)
            try:
                with f:
                    f.write(data)
                    f.flush()
                    os.fsync(f.fileno())
                access.prepare(user.department,path.name,new_revision,user.name,
                               start and start.isoformat(),end and end.isoformat(),temporary=tmp.name)
                if revision:
                    check_version(path, revision)
                    tmp.replace(path)
                else:
                    os.link(tmp, path)
            except FileExistsError:
                raise HTTPException(409, "同名文件已存在") from None
            finally:
                tmp.unlink(missing_ok=True)
        access.reconcile()
        return {"name": path.name, "revision": new_revision}

    @router.delete("/document", dependencies=[Depends(edit)], status_code=202)
    def delete(request: Request, revision: str, body: DeletionRequest | None = None, path=Depends(target)):
        check_version(path, revision)
        pending = access.submit(request.state.user, path.name, revision, body.reason if body else "")
        request.state.target = f"{pending['id']}/{path.name}"
        return pending

    @router.post("/keywords")
    def keywords(request: Request, body: Search):
        from time import perf_counter
        started = perf_counter()
        if not (terms := sorted(set(_tokens(body.query)))):
            raise HTTPException(422, "请输入 1 至 256 字的有效关键词，条数为 1 至 5")
        _, chunks, skipped = KnowledgeSearchTool.create(request.state.ctx)._read_chunks()
        hits = _rank(chunks, terms, body.limit)
        request.state.steps = [{"stage":"tool", "retrieval_ms":round((perf_counter()-started)*1000)}]
        return {"hits": hits, "mode": "bm25", "skipped": skipped}

    @router.post("/sync", dependencies=[Depends(edit)])
    async def sync(request: Request):
        tool = KnowledgeSearchTool.create(request.state.ctx)
        if not tool._model or not os.getenv("NANOBOT_RAG_PASSWORD"):
            raise HTTPException(409, "未配置向量模型或持久化数据库")
        root, chunks, skipped = await asyncio.to_thread(tool._read_chunks)
        if skipped:
            raise HTTPException(409, "存在未完整读取的文档，请处理后再同步")
        if chunks and not room_for_model(embedding=True):
            raise HTTPException(503, "内存不足，已暂停向量同步")
        info = {}
        if await tool._try_db(None, root, chunks, info) is None:
            raise HTTPException(503, "向量数据库不可用，请检查配置和服务状态")
        return info

    return router
