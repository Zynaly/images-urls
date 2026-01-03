from __future__ import annotations

import csv
import io
import json
from datetime import datetime
from pathlib import Path
from typing import List, Tuple
from uuid import uuid4

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

BASE_DIR = Path(__file__).resolve().parent.parent
UPLOAD_DIR = BASE_DIR / "uploads"
DATA_DIR = BASE_DIR / "data"
MANIFEST_FILE = DATA_DIR / "collections.json"

UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
DATA_DIR.mkdir(parents=True, exist_ok=True)

if not MANIFEST_FILE.exists():
    MANIFEST_FILE.write_text("[]", encoding="utf-8")


def load_collections() -> List[dict]:
    try:
        payload = json.loads(MANIFEST_FILE.read_text(encoding="utf-8"))
        if isinstance(payload, list):
            return payload
    except json.JSONDecodeError:
        pass
    return []


def save_collections(data: List[dict]) -> None:
    MANIFEST_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")


def ensure_collection(collections: List[dict], collection_id: str) -> Tuple[int, dict]:
    for idx, collection in enumerate(collections):
        if collection["id"] == collection_id:
            return idx, collection
    raise HTTPException(status_code=404, detail="Collection not found")


def build_file_url(request: Request, stored_name: str) -> str:
    return request.url_for("uploads", path=stored_name)


app = FastAPI(title="Image Collection Studio")
app.mount("/uploads", StaticFiles(directory=UPLOAD_DIR), name="uploads")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


@app.get("/", name="home")
async def list_collections(request: Request):
    collections = load_collections()
    return templates.TemplateResponse(
        "home.html",
        {
            "request": request,
            "collections": collections,
        },
    )


@app.post("/lists")
async def create_collection(request: Request, list_name: str = Form("")):
    collections = load_collections()
    cleaned_name = list_name.strip() or f"Upload batch {len(collections) + 1}"

    collection = {
        "id": uuid4().hex,
        "name": cleaned_name,
        "created_at": datetime.utcnow().isoformat() + "Z",
        "items": [],
    }

    collections.insert(0, collection)
    save_collections(collections)
    return RedirectResponse(url=request.url_for("view_collection", list_id=collection["id"]), status_code=303)


@app.get("/lists/{list_id}", name="view_collection")
async def view_collection(request: Request, list_id: str):
    collections = load_collections()
    _, collection = ensure_collection(collections, list_id)
    return templates.TemplateResponse(
        "list_detail.html",
        {
            "request": request,
            "collection": collection,
        },
    )


@app.post("/lists/{list_id}/upload")
async def upload_to_collection(request: Request, list_id: str, files: List[UploadFile] = File(...)):
    if not files:
        raise HTTPException(status_code=400, detail="No files submitted")

    collections = load_collections()
    idx, collection = ensure_collection(collections, list_id)

    for upload in files:
        if not upload.filename:
            continue

        suffix = Path(upload.filename).suffix.lower()
        if suffix not in {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tiff"}:
            raise HTTPException(status_code=415, detail=f"Unsupported file type: {suffix}")

        stored_name = f"{uuid4().hex}{suffix}"
        destination = UPLOAD_DIR / stored_name

        with destination.open("wb") as buffer:
            buffer.write(await upload.read())

        collection["items"].append(
            {
                "id": uuid4().hex,
                "original_name": upload.filename,
                "stored_name": stored_name,
                "uploaded_at": datetime.utcnow().isoformat() + "Z",
            }
        )

    collections[idx] = collection
    save_collections(collections)
    return RedirectResponse(url=request.url_for("view_collection", list_id=list_id), status_code=303)


@app.post("/lists/{list_id}/delete-items")
async def delete_items(request: Request, list_id: str, item_ids: List[str] = Form(None)):
    if not item_ids:
        raise HTTPException(status_code=400, detail="No images selected for deletion")

    collections = load_collections()
    idx, collection = ensure_collection(collections, list_id)

    remaining = []
    for item in collection["items"]:
        if item["id"] in item_ids:
            file_path = UPLOAD_DIR / item["stored_name"]
            if file_path.exists():
                file_path.unlink()
        else:
            remaining.append(item)

    collection["items"] = remaining
    collections[idx] = collection
    save_collections(collections)
    return RedirectResponse(url=request.url_for("view_collection", list_id=list_id), status_code=303)


@app.post("/lists/{list_id}/delete")
async def delete_collection(request: Request, list_id: str):
    collections = load_collections()
    retained = []
    deleted = None

    for collection in collections:
        if collection["id"] == list_id:
            deleted = collection
        else:
            retained.append(collection)

    if deleted is None:
        raise HTTPException(status_code=404, detail="Collection not found")

    for item in deleted["items"]:
        file_path = UPLOAD_DIR / item["stored_name"]
        if file_path.exists():
            file_path.unlink()

    save_collections(retained)
    return RedirectResponse(url=request.url_for("home"), status_code=303)


@app.get("/lists/{list_id}/export")
async def export_collection_csv(request: Request, list_id: str):
    collections = load_collections()
    _, collection = ensure_collection(collections, list_id)

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["image_name", "url"])

    for item in collection["items"]:
        writer.writerow([item["original_name"], build_file_url(request, item["stored_name"])])

    output.seek(0)
    headers = {"Content-Disposition": f"attachment; filename={collection['name'].replace(' ', '_')}.csv"}
    return StreamingResponse(iter([output.getvalue()]), media_type="text/csv", headers=headers)
