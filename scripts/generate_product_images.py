"""Generate Qwen catalog images; import only after visually reviewing the files."""

from __future__ import annotations

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from backend.integrations import load_dotenv
from backend.catalog import ProductUpdate, update
from PIL import Image

OUTPUT = ROOT / "output" / "imagegen"
MANIFEST = OUTPUT / "catalog-manifest.json"
ANGLES = ("front", "side", "detail")


def now():
    return datetime.now(timezone.utc).isoformat()


def inspect_file(path):
    with Image.open(path) as image:
        image.verify()
    with Image.open(path) as image:
        if image.format != "PNG" or image.size != (1024, 1024):
            raise ValueError(f"Unexpected image format/size: {path.name}")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def generate(products, jobs, workers, interval):
    load_dotenv()
    key = os.getenv("QWEN_API_KEY") or os.getenv("DASHSCOPE_API_KEY", "")
    base = os.getenv("QWEN_IMAGE_BASE_URL", "").rstrip("/")
    model = os.getenv("QWEN_IMAGE_MODEL", "")
    if not key or not model or not base.startswith("https://") or "{" in base:
        raise ValueError("Configure QWEN_API_KEY, QWEN_IMAGE_BASE_URL and QWEN_IMAGE_MODEL in .env")
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    manifest.update(status="generating", mode="qwen_api", model=model, blocker=None)
    manifest.pop("dry_run_passed", None)
    manifest.setdefault("files", {})
    lock = threading.Lock()
    next_request = 0.0
    errors = []

    def save():
        manifest["generated_image_count"] = sum(
            (OUTPUT / f"product-{p['id']:03d}-{angle}.png").is_file()
            for p in manifest["products"] for angle in ANGLES
        )
        manifest["updated_at"] = now()
        temporary = MANIFEST.with_suffix(".tmp")
        temporary.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(MANIFEST)

    def run_product(product):
        nonlocal next_request
        front = OUTPUT / f"product-{product['id']:03d}-front.png"
        for angle in ANGLES:
            job = jobs[f"product-{product['id']:03d}-{angle}.png"]
            path = OUTPUT / job["out"]
            if not path.exists():
                prompt = job["prompt"]
                body = {"model": model, "prompt": prompt, "size": "1024x1024", "n": 1,
                        "prompt_extend": False, "watermark": False}
                if angle != "front":
                    body["image"] = "data:image/png;base64," + base64.b64encode(front.read_bytes()).decode()
                    body["prompt"] = (
                        "将参考图中的商品重新拍摄为一张新的电商商品照片，浅灰白背景，柔和棚拍灯光。"
                        "参考图仅用于保持同款商品的颜色、材质、款式和配件一致。"
                        + (
                            "把商品水平旋转约100度，镜头朝向侧后方，主要展示侧面和背面结构；"
                            "商品整体仍完整入镜。必须与参考图的正面构图明显不同。"
                            if angle == "side" else
                            "镜头大幅推进，拍摄商品上现有的一处关键连接、接口、纹理或做工细节。"
                            "近景特写仅显示商品局部，局部占满画面，商品整体必须超出画框。"
                        )
                        + "只改变相机和构图，不添加功能、文字、商标、水印、手或人物，不拼图。"
                    )
                request = Request(base + "/images/generations", data=json.dumps(body, ensure_ascii=False).encode(),
                                  headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
                                  method="POST")
                for attempt in range(6):
                    with lock:
                        delay = max(0, next_request - time.monotonic())
                        next_request = max(next_request, time.monotonic()) + interval
                    time.sleep(delay)
                    try:
                        with urlopen(request, timeout=180) as response:
                            payload = json.load(response)
                        break
                    except HTTPError as error:
                        if error.code != 429 or attempt == 5:
                            raise
                        cooldown = min(60, 15 * (attempt + 1))
                        with lock:
                            next_request = max(next_request, time.monotonic() + cooldown)
                        print(f"Rate limited {path.name}; retry in {cooldown}s", flush=True)
                # Download before signed output URLs expire; never persist keys or signed URLs.
                with urlopen(payload["data"][0]["url"], timeout=60) as response:
                    raw = response.read()
                temporary = path.with_suffix(".tmp.png")
                temporary.write_bytes(raw)
                inspect_file(temporary)
                temporary.replace(path)
            digest = inspect_file(path)
            with lock:
                recorded = manifest["files"].get(path.name, {})
                if recorded.get("sha256") != digest:
                    manifest["files"][path.name] = {"sha256": digest, "model": model,
                                                  "reference": front.name if angle != "front" else None}
                save()
                print(f"{manifest['generated_image_count']}/{manifest['expected_images']} {path.name}", flush=True)

    def run_safe(product):
        try:
            run_product(product)
        except Exception as error:
            # HTTP bodies may contain request details; store only status and exception class.
            message = f"HTTP {error.code}" if isinstance(error, HTTPError) else type(error).__name__
            with lock:
                errors.append({"product_id": product["id"], "error": message})
                print(f"FAILED product {product['id']}: {message}", flush=True)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(run_safe, products))
    with lock:
        manifest["errors"] = errors
        manifest["status"] = "generation_failed" if errors else "pending_visual_review"
        save()
    if errors:
        raise SystemExit(1)


def import_reviewed(products, database, api_base):
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    imported = set(manifest.get("imported_product_ids", []))
    with sqlite3.connect(database) as conn:
        conn.row_factory = sqlite3.Row
        directory = database.parent / "media"
        directory.mkdir(parents=True, exist_ok=True)
        for product in products:
            current = conn.execute("SELECT * FROM products WHERE id=?", (product["id"],)).fetchone()
            if not current or current["status"] == "DELETED":
                raise ValueError(f"Product {product['id']} was deleted")
            if any(current[field] != product[field] for field in ("title", "category", "description")):
                raise ValueError(f"Product {product['id']} changed; regenerate its images")
            media_files, urls = [], []
            for angle in ANGLES:
                path = OUTPUT / f"product-{product['id']:03d}-{angle}.png"
                digest = inspect_file(path)
                if manifest.get("files", {}).get(path.name, {}).get("sha256") != digest:
                    raise ValueError(f"Image has not been recorded by generation: {path.name}")
                buffer = io.BytesIO()
                with Image.open(path) as image:
                    image.save(buffer, format="WEBP", quality=90)
                raw = buffer.getvalue()
                name = hashlib.sha256(raw).hexdigest() + ".webp"
                media_files.append((path, name, raw))
                urls.append(api_base.rstrip("/") + "/media/" + name)
            if len({name for _, name, _ in media_files}) != 3:
                raise ValueError(f"Product {product['id']} needs three different images")
            old = json.loads(current["images"])
            if old == urls:
                imported.add(product["id"])
                continue
            if old:
                raise ValueError(f"Product {product['id']} already has merchant images; preserve them")
            for path, name, raw in media_files:
                (directory / name).write_bytes(raw)
                (directory / (name + ".ai.json")).write_text(
                    json.dumps({"origin": "ai_generated", "model": manifest["files"][path.name]["model"],
                                "generated_at": now(), "source_file": path.name}, ensure_ascii=False) + "\n",
                    encoding="utf-8",
                )
            update(conn, product["id"], ProductUpdate(expected_version=current["version"], images=urls), now())
            imported.add(product["id"])
        conn.commit()
    manifest["imported_product_ids"] = sorted(imported)
    manifest["status"] = ("complete" if len(imported) == len(manifest["products"]) else
                          "blocked_model_access" if manifest.get("blocker") else "partially_imported")
    manifest["reviewed_at"] = now()
    MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Imported {len(products)} products; {len(imported)} total", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--product", type=int, action="append", help="Restrict to a product ID; repeatable")
    parser.add_argument("--workers", type=int, choices=(1, 2, 3), default=2)
    parser.add_argument("--interval", type=float, default=8, help="Minimum seconds between generation requests")
    parser.add_argument("--import-reviewed", action="store_true", help="Import files after visual review; no API calls")
    parser.add_argument("--database", type=Path, default=ROOT / "data" / "shop.db")
    parser.add_argument("--api-base", default="http://127.0.0.1:8188/api/v1")
    args = parser.parse_args()
    if args.interval < 3.2:
        parser.error("--interval must be at least 3.2 seconds")
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    products = [p for p in manifest["products"] if not args.product or p["id"] in args.product]
    if not products or (args.product and set(args.product) != {p["id"] for p in products}):
        parser.error("Unknown product ID")
    jobs = {job["out"]: job for job in map(json.loads, (OUTPUT / "product-prompts.jsonl").read_text(encoding="utf-8").splitlines())}
    if args.import_reviewed:
        import_reviewed(products, args.database, args.api_base)
    else:
        generate(products, jobs, args.workers, args.interval)


if __name__ == "__main__":
    main()
