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
MANIFEST_FILE = DATA_DIR / "campaigns.json"

UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
DATA_DIR.mkdir(parents=True, exist_ok=True)

if not MANIFEST_FILE.exists():
    MANIFEST_FILE.write_text("[]", encoding="utf-8")


ALLOWED_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tiff"}


def load_campaigns() -> List[dict]:
    try:
        payload = json.loads(MANIFEST_FILE.read_text(encoding="utf-8"))
        if isinstance(payload, list):
            return payload
    except json.JSONDecodeError:
        pass
    return []


def save_campaigns(data: List[dict]) -> None:
    MANIFEST_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")


def ensure_campaign(campaigns: List[dict], campaign_id: str) -> Tuple[int, dict]:
    for idx, campaign in enumerate(campaigns):
        if campaign["id"] == campaign_id:
            return idx, campaign
    raise HTTPException(status_code=404, detail="Campaign not found")


def build_file_url(request: Request, stored_name: str) -> str:
    return request.url_for("uploads", path=stored_name)


app = FastAPI(title="Image Campaign Studio")
app.mount("/uploads", StaticFiles(directory=UPLOAD_DIR), name="uploads")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


@app.get("/", name="home")
async def landing(request: Request):
    campaigns = load_campaigns()
    return templates.TemplateResponse(
        "index.html",
        {
            "request": request,
            "campaigns": campaigns,
        },
    )


@app.post("/upload", name="upload_campaign")
async def upload_campaign(
    request: Request,
    files: List[UploadFile] = File(..., description="Upload multiple images"),
    campaign_name: str = Form(""),
):
    if not files:
        raise HTTPException(status_code=400, detail="No files submitted")

    campaigns = load_campaigns()

    name = campaign_name.strip() or f"Campaign {len(campaigns) + 1}"
    campaign_id = uuid4().hex
    campaign_folder = UPLOAD_DIR / campaign_id
    campaign_folder.mkdir(exist_ok=True)

    items = []
    for upload in files:
        if not upload.filename:
            continue
        suffix = Path(upload.filename).suffix.lower()
        if suffix not in ALLOWED_SUFFIXES:
            raise HTTPException(status_code=415, detail=f"Unsupported file type: {suffix}")

        stored_name = f"{uuid4().hex}{suffix}"
        destination = campaign_folder / stored_name

        with destination.open("wb") as buffer:
            buffer.write(await upload.read())

        items.append(
            {
                "id": uuid4().hex,
                "original_name": upload.filename,
                "stored_name": stored_name,
                "uploaded_at": datetime.utcnow().isoformat() + "Z",
            }
        )

    if not items:
        raise HTTPException(status_code=400, detail="All files were empty")

    campaign = {
        "id": campaign_id,
        "name": name,
        "created_at": datetime.utcnow().isoformat() + "Z",
        "items": items,
    }

    campaigns.insert(0, campaign)
    save_campaigns(campaigns)

    # Prepare CSV response immediately
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["image_name", "url"])
    for item in items:
        writer.writerow([item["original_name"], build_file_url(request, f"{campaign_id}/{item['stored_name']}")])

    output.seek(0)
    headers = {"Content-Disposition": f"attachment; filename={campaign['name'].replace(' ', '_')}.csv"}
    return StreamingResponse(iter([output.getvalue()]), media_type="text/csv", headers=headers)


@app.get("/campaigns/{campaign_id}", name="view_campaign")
async def view_campaign(request: Request, campaign_id: str):
    campaigns = load_campaigns()
    _, campaign = ensure_campaign(campaigns, campaign_id)
    return templates.TemplateResponse(
        "campaign_detail.html",
        {
            "request": request,
            "campaign": campaign,
        },
    )


@app.get("/campaigns/{campaign_id}/export")
async def export_campaign_csv(request: Request, campaign_id: str):
    campaigns = load_campaigns()
    _, campaign = ensure_campaign(campaigns, campaign_id)

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["image_name", "url"])
    for item in campaign["items"]:
        writer.writerow([item["original_name"], build_file_url(request, f"{campaign_id}/{item['stored_name']}")])

    output.seek(0)
    headers = {"Content-Disposition": f"attachment; filename={campaign['name'].replace(' ', '_')}.csv"}
    return StreamingResponse(iter([output.getvalue()]), media_type="text/csv", headers=headers)


@app.post("/campaigns/{campaign_id}/delete-items")
async def delete_campaign_items(request: Request, campaign_id: str, item_ids: List[str] = Form(None)):
    if not item_ids:
        raise HTTPException(status_code=400, detail="No images selected for deletion")

    campaigns = load_campaigns()
    idx, campaign = ensure_campaign(campaigns, campaign_id)

    remaining = []
    for item in campaign["items"]:
        if item["id"] in item_ids:
            file_path = UPLOAD_DIR / campaign_id / item["stored_name"]
            if file_path.exists():
                file_path.unlink()
        else:
            remaining.append(item)

    campaign["items"] = remaining
    campaigns[idx] = campaign
    save_campaigns(campaigns)
    return RedirectResponse(url=request.url_for("view_campaign", campaign_id=campaign_id), status_code=303)


@app.post("/campaigns/{campaign_id}/delete")
async def delete_campaign(request: Request, campaign_id: str):
    campaigns = load_campaigns()
    retained = []
    deleted = None

    for campaign in campaigns:
        if campaign["id"] == campaign_id:
            deleted = campaign
        else:
            retained.append(campaign)

    if deleted is None:
        raise HTTPException(status_code=404, detail="Campaign not found")

    folder = UPLOAD_DIR / campaign_id
    if folder.exists():
        for child in folder.iterdir():
            if child.is_file():
                child.unlink()
        folder.rmdir()

    save_campaigns(retained)
    return RedirectResponse(url=request.url_for("home"), status_code=303)
